"""docker-image.yml 구조 시험(텍스트 기준): 캐시 선택·push 분리·검증 생략·동시성 그룹."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

TEXT = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "docker-image.yml").read_text(encoding="utf-8")


def code(text: str = TEXT) -> str:
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


def step(name_or_id: str) -> str:
    parts = re.split(r"^      - ", code(), flags=re.M)[1:]
    return next(p for p in parts if name_or_id in p.splitlines()[0] or p.startswith(f"id: {name_or_id}"))


def test_new_inputs_and_defaults():
    head = TEXT.split("\nsecrets:", 1)[0]
    for name, typ, default in (("cache_registry", "string", "''"), ("push", "boolean", "true"), ("skip_checks", "boolean", "false")):
        m = re.search(rf"^      {name}:\n(?:        .*\n)*?        default: {default}\n", head, flags=re.M)
        assert m and f"type: {typ}" in m.group(0), name


def test_concurrency_group_splits_push_and_check():
    g = re.search(r"^  group: (.*)$", TEXT, flags=re.M).group(1)
    assert "inputs.channel" in g and "inputs.label" in g
    assert "inputs.push && 'push' || 'check'" in g


def test_cache_step_probes_registry_on_build_runner():
    s = step("cache")
    assert "inputs.cache_registry || vars.BUILD_CACHE" in s
    assert "curl -fsS --max-time 5" in s and "/v2/" in s
    assert "registry.insecure=true" in s and "mode=max" in s
    assert "type=gha" in s
    assert "tr '[:upper:]' '[:lower:]'" in s and "cache-%s" in s
    assert "buildkitd-config" not in code()


def test_build_uses_selected_cache_everywhere():
    c = code()
    assert "cache-from: ${{ steps.cache.outputs.from }}" not in c  # 플랫폼 구분 없는 캐시는 없다
    # 플랫폼 빌드·test_target 은 자기 캐시에서 읽고, load 빌드만 자기 캐시에 쓴다
    assert c.count("cache-from: ${{ steps.cache.outputs.from_amd64 }}") == 2
    assert c.count("cache-from: ${{ steps.cache.outputs.from_arm64 }}") == 2
    assert c.count("cache-to: ${{ steps.cache.outputs.to_amd64 }}") == 1
    assert c.count("cache-to: ${{ steps.cache.outputs.to_arm64 }}") == 1
    assert "steps.cache.outputs.to }}" not in c


def test_cache_refs_are_split_per_platform_and_amd64_keeps_old_name():
    s = step("cache")
    # registry: amd64 는 기존 ref, arm64 는 접미사. gha: arm64 만 scope
    assert 'r=$ref; [ "$arch" = arm64 ] && r="$ref-arm64"' in s
    assert 'echo "from_amd64=type=gha"' in s and 'echo "from_arm64=type=gha,scope=arm64"' in s
    assert 'echo "to_amd64=type=gha,mode=max"' in s and 'echo "to_arm64=type=gha,scope=arm64,mode=max"' in s
    assert 'ref=$(printf \'%s/%s/%s:cache-%s\' "$HOST" "$REPO" "${IMAGE##*/}" "$CHANNEL"' in s


def test_manifest_push_reads_both_platform_caches():
    multi = next(p for p in re.split(r"^      - ", code(), flags=re.M)[1:] if "태그 push(매니페스트 목록)" in p.splitlines()[0])
    assert "steps.cache.outputs.from_amd64" in multi and "steps.cache.outputs.from_arm64" in multi
    assert "cache-to" not in multi


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash 필요")
def test_cache_step_registry_refs_differ(tmp_path):
    import http.server, threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}")
        def log_message(self, *a): pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    out = tmp_path / "out"; out.write_text("", encoding="utf-8")
    env = {"PATH": os.environ.get("PATH", ""), "GITHUB_OUTPUT": str(out), "HOST": f"127.0.0.1:{srv.server_address[1]}",
           "REPO": "O/R", "CHANNEL": "dev", "IMAGE": "ghcr.io/o/App", "SKIP_CHECKS": "true"}
    r = subprocess.run(["bash", "-c", run_block(step("cache"))], env=env, capture_output=True, text=True, encoding="utf-8", check=False)
    srv.shutdown()
    assert r.returncode == 0, r.stderr
    o = dict(l.split("=", 1) for l in out.read_text(encoding="utf-8").splitlines())
    assert o["from_amd64"].endswith("/o/r/app:cache-dev,registry.insecure=true")  # 기존 이름
    assert o["from_arm64"].endswith("/o/r/app:cache-dev-arm64,registry.insecure=true")
    assert o["from_amd64"] != o["from_arm64"] and o["to_amd64"] != o["to_arm64"]
    assert o["skip"] == "true"


def test_push_false_skips_login_and_push():
    assert "if: inputs.push" in step("docker/login-action")
    assert "if: inputs.push" in step("태그 push")


def test_skip_checks_only_with_registry_cache():
    s = step("cache")
    assert '[ "$use" = true ] && [ "${SKIP_CHECKS}" = true ]' in s
    for name in ("이미지 검증", "시험 단계 빌드"):
        assert "steps.cache.outputs.skip != 'true'" in step(name)
    # 기본값(입력 없음)은 기존 동작: 검증 조건은 원래 조건을 유지
    assert "inputs.verify_command != ''" in step("이미지 검증")
    assert "inputs.test_target != ''" in step("시험 단계 빌드")


# --- platforms·wheel 아티팩트·러너 필수 ---

BASH = shutil.which("bash")


def input_block(name: str) -> str:
    m = re.search(rf"^      {name}:\n((?:        .*\n)+)", TEXT.split("\nsecrets:", 1)[0], flags=re.M)
    assert m, name
    return m.group(1)


def run_block(step_text: str) -> str:
    lines = step_text.split("run: |\n", 1)[1].splitlines()
    indent = len(lines[0]) - len(lines[0].lstrip())
    return "\n".join(l[indent:] for l in lines if l.strip())


def test_runner_is_required_without_github_default():
    block = input_block("runner")
    assert "required: true" in block and "default" not in block
    assert "-latest" not in code()


def test_new_inputs_defaults():
    assert "default: linux/amd64" in input_block("platforms")
    for name in ("wheels_artifact_amd64", "wheels_artifact_arm64"):
        assert "default: ''" in input_block(name)


def test_single_platform_keeps_load_then_docker_push():
    push = step("태그 push")
    assert "steps.plat.outputs.multi == 'true'" in push  # 첫 일치는 매니페스트 목록 단계
    single = next(p for p in re.split(r"^      - ", code(), flags=re.M)[1:] if p.startswith("name: 태그 push\n"))
    assert "steps.plat.outputs.multi != 'true'" in single and "docker push" in single


def test_multi_push_is_one_build_push_action_without_load():
    multi = next(p for p in re.split(r"^      - ", code(), flags=re.M)[1:] if "태그 push(매니페스트 목록)" in p.splitlines()[0])
    assert "docker/build-push-action@v6" in multi
    assert "platforms: ${{ steps.plat.outputs.list }}" in multi
    assert "load: false" in multi and "push: true" in multi
    assert "build-contexts: ${{ steps.wheels.outputs.contexts }}" in multi


def test_load_builds_per_platform_skip_only_when_multi_and_skip_applies():
    for arch in ("amd64", "arm64"):
        s = step(f"build-{arch}")
        assert f"steps.plat.outputs.{arch} == 'true'" in s
        assert "steps.plat.outputs.multi != 'true' || steps.cache.outputs.skip != 'true'" in s
        assert f"platforms: linux/{arch}" in s and "load: true" in s
        assert "steps.checktags.outputs." + arch in s


def test_wheels_become_named_context():
    c = code()
    assert "inputs.wheels_artifact_amd64" in c and "docker-wheels/amd64" in c and "docker-wheels/arm64" in c
    assert 'echo "contexts=wheels=$DIR"' in c


def _run_plat(tmp_path, platforms, amd64="", arm64=""):
    out = tmp_path / "out"
    out.write_text("", encoding="utf-8")
    env = {"PATH": os.environ.get("PATH", ""), "GITHUB_OUTPUT": str(out), "PLATFORMS": platforms,
           "WHEELS_AMD64": amd64, "WHEELS_ARM64": arm64}
    r = subprocess.run([BASH, "-c", run_block(step("plat"))], env=env, capture_output=True, text=True, encoding="utf-8", check=False)
    return r, dict(l.split("=", 1) for l in out.read_text(encoding="utf-8").splitlines())


@pytest.mark.skipif(BASH is None, reason="bash 필요")
@pytest.mark.parametrize(
    ("platforms", "amd64", "arm64", "multi", "list_"),
    [
        ("linux/amd64", "true", "false", "false", "linux/amd64"),
        ("linux/arm64", "false", "true", "false", "linux/arm64"),
        ("linux/amd64,linux/arm64", "true", "true", "true", "linux/amd64,linux/arm64"),
        ("linux/arm64, linux/amd64", "true", "true", "true", "linux/arm64,linux/amd64"),
    ],
)
def test_plat_step_accepts(tmp_path, platforms, amd64, arm64, multi, list_):
    r, out = _run_plat(tmp_path, platforms)
    assert r.returncode == 0, r.stderr
    assert (out["amd64"], out["arm64"], out["multi"], out["list"]) == (amd64, arm64, multi, list_)


@pytest.mark.skipif(BASH is None, reason="bash 필요")
@pytest.mark.parametrize("platforms", ["", "linux/arm/v7", "linux/amd64,linux/amd64", "windows/amd64"])
def test_plat_step_rejects(tmp_path, platforms):
    r, _ = _run_plat(tmp_path, platforms)
    assert r.returncode == 1 and "입력 오류" in r.stderr


@pytest.mark.skipif(BASH is None, reason="bash 필요")
def test_plat_step_requires_wheel_artifact_for_each_platform(tmp_path):
    r, _ = _run_plat(tmp_path, "linux/amd64,linux/arm64", amd64="wheels-Linux")
    assert r.returncode == 1 and "wheels_artifact_arm64" in r.stderr
    r, _ = _run_plat(tmp_path, "linux/amd64,linux/arm64", amd64="wheels-Linux", arm64="wheels-Linux-arm64")
    assert r.returncode == 0, r.stderr


def test_binfmt_check_only_for_arm64_and_reads_buildx_platforms():
    s = step("binfmt 확인")
    assert "steps.plat.outputs.arm64 == 'true'" in s
    assert "docker buildx inspect --bootstrap" in s and "qemu-user-static" in s
