"""publish_dist.py 테스트: gh 호출은 subprocess.run 대체(가짜)로 기록하고 응답한다."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import publish_dist

EXAMPLE = Path(__file__).parent / "data" / "SHA256SUMS.example"
WHEEL_L = "app-1.0.0-cp315-cp315-manylinux_2_28_x86_64.whl"
WHEEL_W = "app-1.0.0-cp315-cp315-win_amd64.whl"
PATTERNS = ["app-*-manylinux*.whl", "app-*-win_amd64.whl"]


class FakeGh:
    """gh 명령을 기록하고 소스 첨부·배포 저장소 상태를 흉내 낸다."""

    def __init__(self, tmp_path, dist_tags=(), exists=False, source_assets=(WHEEL_L, WHEEL_W), dist_assets=None):
        self.calls: list[list[str]] = []
        self.envs: list[dict] = []
        self.dist_tags = list(dist_tags)
        self.exists = exists
        self.source_assets = list(source_assets)
        self.dist_assets = dist_assets  # None 이면 업로드한 것을 그대로 반영
        self.uploaded: dict[str, int] = {}
        self.view_stderr = "release not found"
        self.size_delta = 0
        self.draft = True

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        self.envs.append(kwargs.get("env", {}))
        args = cmd[1:]
        out, rc = "", 0
        if args[:2] == ["release", "download"]:
            dest = Path(args[args.index("-D") + 1])
            for name in self.source_assets:
                (dest / name).write_bytes(name.encode())
        elif args[:2] == ["release", "view"] and "--json" not in args:
            rc = 0 if self.exists else 1
            if rc:
                return subprocess.CompletedProcess(cmd, rc, stdout="", stderr=self.view_stderr)
        elif args[:2] == ["release", "view"]:
            names = self.dist_assets if self.dist_assets is not None else list(self.uploaded)
            assets = [{"name": n, "size": self.uploaded.get(n, 1) + self.size_delta} for n in names]
            out = json.dumps({"isDraft": self.draft, "assets": assets})
        elif args[:2] == ["release", "upload"]:
            files = [a for a in args[3:] if not a.startswith("-") and a != args[args.index("-R") + 1]]
            self.uploaded.update({Path(f).name: Path(f).stat().st_size for f in files})
        elif args[:2] == ["release", "edit"]:
            if "--draft=false" in args:
                self.draft = False
        elif args[0] == "api":
            out = "\n".join(self.dist_tags)
        return subprocess.CompletedProcess(cmd, rc, stdout=out, stderr="")

    def find(self, *prefix):
        return [c[1:] for c in self.calls if c[1 : 1 + len(prefix)] == list(prefix)]


@pytest.fixture
def gh(tmp_path, monkeypatch):
    fake = FakeGh(tmp_path)
    monkeypatch.setattr(publish_dist.subprocess, "run", fake)
    return fake


def run_publish(tmp_path, capsys, *extra, tag="v1.0.0"):
    argv = ["publish", "--source", "o/app", "--dist", "o/app-dist", "--tag", tag,
            "--work", str(tmp_path / "work"), *extra]
    if "--expect" not in extra:
        for p in PATTERNS:
            argv += ["--expect", p]
    code = publish_dist.main(argv)
    return code, json.loads(capsys.readouterr().out)


# --- 태그·판 비교 ---

@pytest.mark.parametrize("tag", ["v1.2.3", "v0.0.1", "v10.20.30"])
def test_formal_tags_accepted(tag):
    assert publish_dist.tag_key(tag) is not None


@pytest.mark.parametrize("tag", ["1.2.3", "v1", "v1.2", "v1.2.3-rc1", "v1.2.3.dev1", "0.2.0.dev1-gabc", "v1.2.3x"])
def test_non_formal_tags_rejected(tag):
    assert publish_dist.tag_key(tag) is None


def test_invalid_tag_is_usage_error():
    with pytest.raises(SystemExit) as exc:
        publish_dist.main(["mark-latest", "--dist", "o/app-dist", "--tag", "v1"])
    assert exc.value.code == 2


def test_is_highest_compares_numbers_not_text():
    assert publish_dist.is_highest("v1.10.0", ["v1.9.0", "v1.2.0"])
    assert not publish_dist.is_highest("v1.9.0", ["v1.10.0"])
    assert publish_dist.is_highest("v1.0.0", ["v1.0.0", "v1", "latest", "0.9.dev1-gabc"])
    assert publish_dist.is_highest("v0.1.0", [])


# --- SHA256SUMS ---

def test_sums_format_matches_sha256sum_and_roundtrips(tmp_path):
    for name in (WHEEL_W, WHEEL_L):
        (tmp_path / name).write_bytes(name.encode())
    text = publish_dist.format_sums([tmp_path / WHEEL_W, tmp_path / WHEEL_L])
    lines = text.splitlines()
    assert text.endswith("\n")
    assert [line[66:] for line in lines] == sorted([WHEEL_L, WHEEL_W])
    assert all(line[64:66] == "  " for line in lines)
    expected = subprocess.run(
        ["sha256sum", WHEEL_L, WHEEL_W], cwd=tmp_path, capture_output=True, text=True
    )
    if expected.returncode == 0:
        assert text == expected.stdout
    assert publish_dist.parse_sums(text) == {n: publish_dist.sha256_of(tmp_path / n) for n in (WHEEL_L, WHEEL_W)}


def test_parse_example_file_and_binary_marker():
    sums = publish_dist.parse_sums(EXAMPLE.read_text(encoding="utf-8"))
    assert set(sums) == {WHEEL_L, WHEEL_W, "install.sh"}
    h = "a" * 64
    assert publish_dist.parse_sums(f"{h} *file.whl\n{h.upper()}  other.whl\n\n") == {
        "file.whl": h, "other.whl": h
    }


@pytest.mark.parametrize("bad", ["abc  file", "z" * 64 + "  file", "a" * 64 + " file", "a" * 64 + "file"])
def test_parse_rejects_malformed_line(bad):
    with pytest.raises(publish_dist.DistError):
        publish_dist.parse_sums(bad)


# --- expect 패턴 ---

def test_check_expect_ok_and_failures():
    names = [WHEEL_L, WHEEL_W]
    assert publish_dist.check_expect(names, PATTERNS) == []
    assert publish_dist.check_expect(names, PATTERNS + ["install.sh"])  # 매칭 0개
    assert publish_dist.check_expect(names + ["extra.whl"], PATTERNS)  # 안 맞는 첨부
    assert publish_dist.check_expect(names + ["app-2-win_amd64.whl"], PATTERNS)  # 한 패턴에 둘


def test_load_expect_reads_file_and_literal(tmp_path):
    f = tmp_path / "expect.txt"
    f.write_text("# 주석\napp-*.whl\n\ninstall.sh\n", encoding="utf-8")
    assert publish_dist.load_expect([str(f), "a\nb"]) == ["app-*.whl", "install.sh", "a", "b"]


# --- publish ---

def test_publish_order_draft_then_assets_then_sums_last_then_public(tmp_path, gh, capsys):
    code, out = run_publish(tmp_path, capsys)
    assert code == 0 and out["ok"] and out["assets"] == 3
    kinds = [c[1:3] for c in gh.calls if c[1] == "release"]
    create = gh.find("release", "create")[0]
    assert "--draft" in create and "--generate-notes" not in create and "--target" not in create
    uploads = gh.find("release", "upload")
    assert len(uploads) == 2
    assert all("--clobber" in u for u in uploads)
    assert [Path(a).name for a in uploads[0] if a.endswith(".whl")] == sorted([WHEEL_L, WHEEL_W])
    assert Path(uploads[1][3]).name == "SHA256SUMS" and not any(a.endswith(".whl") for a in uploads[1])
    order = [k for k in kinds if k[1] in ("create", "upload", "edit")]
    assert order == [["release", "create"], ["release", "upload"], ["release", "upload"], ["release", "edit"]]
    assert "--draft=false" in gh.find("release", "edit")[0]
    sums = publish_dist.parse_sums((tmp_path / "work/assets/SHA256SUMS").read_text(encoding="utf-8"))
    assert set(sums) == {WHEEL_L, WHEEL_W}


def test_notes_are_fixed_text_without_source_notes(tmp_path, gh, capsys):
    gh.source_assets += ["install.sh", "install.ps1"]
    code, _ = run_publish(tmp_path, capsys, "--expect", "app-*.whl", "--expect", "install.*")
    # 같은 패턴 하나가 두 wheel 에 맞으므로 실패해야 한다(패턴마다 정확히 하나)
    assert code == 1
    code, _ = run_publish(tmp_path, capsys, "--expect", PATTERNS[0], "--expect", PATTERNS[1],
                          "--expect", "install.sh", "--expect", "install.ps1")
    assert code == 0
    create = gh.find("release", "create")[0]
    notes = create[create.index("--notes") + 1]
    assert "releases/download/v1.0.0/install.sh" in notes and "install.ps1" in notes
    assert "sha256sum -c SHA256SUMS --ignore-missing" in notes


def test_existing_release_uses_clobber_and_skips_create(tmp_path, gh, capsys):
    gh.exists = True
    gh.draft = False
    code, out = run_publish(tmp_path, capsys)
    assert code == 0
    assert gh.find("release", "create") == []
    assert all("--clobber" in u for u in gh.find("release", "upload"))


def test_latest_auto_only_when_highest(tmp_path, gh, capsys):
    gh.dist_tags = ["v1.1.0", "v0.9.0"]
    code, out = run_publish(tmp_path, capsys, tag="v1.0.0")
    assert code == 0 and out["latest"] is False
    assert "--latest=false" in gh.find("release", "edit")[0]


def test_latest_auto_marks_when_highest(tmp_path, gh, capsys):
    gh.dist_tags = ["v0.9.0", "v1.0.0"]
    code, out = run_publish(tmp_path, capsys, tag="v1.0.0")
    assert out["latest"] is True
    assert "--latest=true" in gh.find("release", "edit")[0]


def test_latest_false_never_latest(tmp_path, gh, capsys):
    code, out = run_publish(tmp_path, capsys, "--latest", "false")
    assert out["latest"] is False
    assert "--latest=false" in gh.find("release", "edit")[0]
    assert gh.find("api") == []


def test_source_attachment_mismatch_fails_before_upload(tmp_path, gh, capsys):
    gh.source_assets = [WHEEL_L]
    code, out = run_publish(tmp_path, capsys)
    assert code == 1 and not out["ok"]
    assert gh.find("release", "create") == [] and gh.find("release", "upload") == []


def test_post_upload_check_fails_on_attachment_count(tmp_path, gh, capsys):
    gh.dist_assets = [WHEEL_L, "SHA256SUMS"]  # wheel 하나 빠짐
    code, out = run_publish(tmp_path, capsys)
    assert code == 1 and "검사 실패" in out["error"]


def test_post_upload_check_fails_on_extra_attachment(tmp_path, gh, capsys):
    gh.dist_assets = [WHEEL_L, WHEEL_W, "stray.txt", "SHA256SUMS"]
    code, out = run_publish(tmp_path, capsys)
    assert code == 1


def test_post_upload_check_fails_when_sums_missing(tmp_path, gh, capsys):
    gh.dist_assets = [WHEEL_L, WHEEL_W]
    code, _ = run_publish(tmp_path, capsys)
    assert code == 1


def test_gh_failure_returns_exit_1(tmp_path, monkeypatch, capsys):
    def boom(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTP 401")

    monkeypatch.setattr(publish_dist.subprocess, "run", boom)
    code, out = run_publish(tmp_path, capsys)
    assert code == 1 and "401" in out["error"]


def test_dist_calls_use_dist_token_and_source_calls_do_not(tmp_path, gh, monkeypatch, capsys):
    monkeypatch.setenv("GH_TOKEN", "source-token")
    monkeypatch.setenv("DIST_GH_TOKEN", "dist-token")
    run_publish(tmp_path, capsys)
    for call, env in zip(gh.calls, gh.envs):
        expected = "source-token" if call[1:3] == ["release", "download"] else "dist-token"
        assert env["GH_TOKEN"] == expected
        assert "DIST_GH_TOKEN" not in env


# --- mark-latest ---

def test_mark_latest_marks_highest(gh, capsys):
    gh.dist_tags = ["v1.0.0", "v1.1.0"]
    code = publish_dist.main(["mark-latest", "--dist", "o/app-dist", "--tag", "v1.1.0"])
    assert code == 0
    assert json.loads(capsys.readouterr().out)["action"] == "marked"
    assert gh.find("release", "edit")[0][-1] == "--latest"


def test_mark_latest_noop_when_higher_exists(gh, capsys):
    gh.dist_tags = ["v1.0.0", "v1.1.0"]
    code = publish_dist.main(["mark-latest", "--dist", "o/app-dist", "--tag", "v1.0.0"])
    assert code == 0
    assert json.loads(capsys.readouterr().out)["action"] == "skipped"
    assert gh.find("release", "edit") == []


def test_mark_latest_fails_when_release_missing(gh, capsys):
    gh.dist_tags = ["v1.0.0"]
    assert publish_dist.main(["mark-latest", "--dist", "o/app-dist", "--tag", "v1.1.0"]) == 1


# --- 재실행·실패 처리 ---

def test_failed_check_leaves_draft_then_rerun_reuses_it(tmp_path, gh, capsys):
    gh.dist_assets = [WHEEL_L, "SHA256SUMS"]
    code, _ = run_publish(tmp_path, capsys)
    assert code == 1
    assert gh.find("release", "edit") == []  # 검사 실패 → 공개·latest 변경 없음
    assert gh.draft is True
    gh.dist_assets = None
    gh.exists = True  # draft 가 남아 있어 view 가 성공
    code, out = run_publish(tmp_path, capsys)
    assert code == 0 and gh.draft is False
    assert len(gh.find("release", "create")) == 1  # 재실행은 create 안 함


def test_public_release_rerun_with_failed_check_keeps_latest(tmp_path, gh, capsys):
    gh.exists = True
    gh.draft = False
    gh.dist_assets = [WHEEL_L, WHEEL_W, "stray.txt", "SHA256SUMS"]
    code, _ = run_publish(tmp_path, capsys)
    assert code == 1
    assert gh.find("release", "edit") == []


def test_view_failure_other_than_not_found_does_not_create(tmp_path, gh, capsys):
    gh.view_stderr = "HTTP 502: Bad Gateway"
    code, out = run_publish(tmp_path, capsys)
    assert code == 1 and "502" in out["error"]
    assert gh.find("release", "create") == [] and gh.find("release", "upload") == []


def test_size_mismatch_fails(tmp_path, gh, capsys):
    gh.size_delta = 1
    code, out = run_publish(tmp_path, capsys)
    assert code == 1 and "크기" in out["error"]
    assert gh.find("release", "edit") == []
