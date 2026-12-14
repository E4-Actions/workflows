"""워크플로 job 그래프 모의 실행(시험 도우미): `needs`·`if` 를 읽어 어떤 job 이 도는지 계산한다.

GitHub 규칙 중 이 저장소가 기대는 것만 흉내 낸다.
- 상태 함수(`cancelled()`·`always()`)가 없는 `if` 는 조상 job 이 모두 성공이어야 돈다(조상의 건너뜀도 전파).
- 값은 `&&`·`||`·`!`·`==`·`!=` 과 점으로 이은 이름만 다룬다.
"""

from __future__ import annotations

import re
from pathlib import Path

WF_DIR = Path(__file__).resolve().parent.parent / ".github" / "workflows"
TOKEN = re.compile(
    r"\s*(?:(?P<str>'[^']*')|(?P<op>&&|\|\||==|!=|!|\(|\))|(?P<fn>cancelled\(\)|always\(\))"
    r"|(?P<json>fromJSON\((?P<src>[\w.-]+)\)\.(?P<key>\w+))|(?P<name>[A-Za-z][\w-]*(?:\.[\w-]+)*))"
)
OPS = {"&&": " and ", "||": " or ", "!": " not ", "==": "==", "!=": "!=", "(": "(", ")": ")"}


def code(text: str) -> str:
    """주석 줄 제거."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def jobs(name: str) -> dict[str, str]:
    """job 이름 → 본문(주석 제거)."""
    body = code((WF_DIR / f"{name}.yml").read_text(encoding="utf-8")).split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z][a-z0-9-]*):\n", body, flags=re.MULTILINE)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


def needs(body: str) -> list[str]:
    found = re.search(r"^    needs: (.*)$", body, flags=re.MULTILINE)
    return re.findall(r"[a-z][a-z0-9-]*", found.group(1)) if found else []


def granted(body: str) -> dict[str, str]:
    """job 이 선언한 권한(없으면 파일 첫머리의 기본인 contents: read)."""
    block = re.search(r"^    permissions:\n((?:      .*\n)+)", body, flags=re.MULTILINE)
    return dict(re.findall(r"([\w-]+): (\w+)", block.group(1))) if block else {"contents": "read"}


def permission_excess(name: str, limit: dict[str, str]) -> list[str]:
    """부르는 job 의 권한 `limit` 을 넘는 안쪽 job(중첩 포함). 하나라도 있으면 GitHub 은 시작 전에 startup_failure."""
    level = {"none": 0, "read": 1, "write": 2}
    over: list[str] = []
    for job, body in jobs(name).items():
        have = granted(body)
        over += [f"{name}/{job}: {k}" for k, v in have.items() if level[v] > level[limit.get(k, "none")]]
        target = re.search(r"^    uses: \./\.github/workflows/(.*)\.yml$", body, flags=re.MULTILINE)
        if target:
            over += permission_excess(target.group(1), have)
    return over


def condition(body: str) -> str:
    """job 의 `if` 식(없으면 빈 값, 접은 여러 줄 포함)."""
    found = re.search(r"^    if: (?:>-\n((?:      .*\n)+)|(.*)$)", body, flags=re.MULTILINE)
    if not found:
        return ""
    text = " ".join((found.group(1) or found.group(2)).split())
    return text.removeprefix("${{").removesuffix("}}").strip()


def evaluate(expression: str, values: dict[str, object]) -> bool:
    """식의 참·거짓. `values` 에 없는 이름은 시험 오류로 본다."""
    out, pos = [], 0
    expression = expression.strip()
    while pos < len(expression):
        token = TOKEN.match(expression, pos)
        assert token, f"읽지 못한 식: {expression[pos:]}"
        pos = token.end()
        if token["str"]:
            out.append(repr(token["str"][1:-1]))
        elif token["op"]:
            out.append(OPS[token["op"]])
        elif token["fn"]:
            out.append(" True " if token["fn"] == "always()" else " False ")
        elif token["json"]:
            out.append(repr(values[token["src"]][token["key"]]))
        else:
            out.append(repr(values[token["name"]]))
    return bool(eval("".join(out), {"__builtins__": {}}))


def simulate(
    name: str, values: dict[str, object], *, fail: tuple[str, ...] = (), outputs: dict[str, dict[str, str]] | None = None
) -> dict[str, str]:
    """job → success·failure·skipped. `fail` 은 돌면 실패하는 job, `outputs` 는 성공한 job 의 출력."""
    table = jobs(name)
    results: dict[str, str] = {}

    def ancestors(job: str) -> set[str]:
        direct = needs(table[job])
        return set(direct).union(*(ancestors(d) for d in direct)) if direct else set()

    for job, body in table.items():
        upstream = needs(body)
        assert all(u in results for u in upstream), f"{job} 이 뒤 job 을 기다림"
        expression = condition(body)
        ctx = dict(values)
        for up in upstream:
            ctx[f"needs.{up}.result"] = results[up]
            keys = set(re.findall(rf"needs\.{up}\.outputs\.(\w+)", expression))
            given = (outputs or {}).get(up, {}) if results[up] == "success" else {}
            ctx |= {f"needs.{up}.outputs.{k}": given.get(k, "") for k in keys if f"needs.{up}.outputs.{k}" not in values}
        run = all(results[a] == "success" for a in ancestors(job)) if not re.search(r"(cancelled|always)\(\)", expression) else True
        if run and expression:
            run = evaluate(expression, ctx)
        results[job] = ("failure" if job in fail else "success") if run else "skipped"
    return results
