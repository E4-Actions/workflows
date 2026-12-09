"""docker-image.yml 구조 시험(텍스트 기준): 캐시 선택·push 분리·검증 생략·동시성 그룹."""

from __future__ import annotations

import re
from pathlib import Path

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
    assert c.count("cache-from: ${{ steps.cache.outputs.from }}") == 2
    assert c.count("cache-to: ${{ steps.cache.outputs.to }}") == 1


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
