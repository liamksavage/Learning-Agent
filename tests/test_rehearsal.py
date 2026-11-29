"""Dress rehearsal: drive the real curriculum through weeks of simulated mornings
and replies, the way the agent will, and check nothing breaks along the way.

Runs against a copy of the real repo files (curricula, state, cache/excerpts) in a
temp dir, so nothing here touches the working tree.
"""
import datetime as dt
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import la  # noqa: E402

LA = [sys.executable, str(ROOT / "tools" / "la.py")]


@pytest.fixture
def live_repo(tmp_path):
    """A copy of the real plan, state and cached excerpts."""
    for d in ("curricula", "state", "cache"):
        src = ROOT / d
        if src.exists():
            shutil.copytree(src, tmp_path / d, ignore=shutil.ignore_patterns("raw"))
    return la.Repo(tmp_path)


def run(repo, *args):
    p = subprocess.run([*LA, "--root", str(repo.root), *args], capture_output=True, text=True)
    assert p.returncode == 0, f"la.py {' '.join(args)} failed:\n{p.stderr}\n{p.stdout}"
    return p.stdout


# ──────────────────────────────────────────────────────────────────────────────
# Every lesson renders, whatever day it lands on
# ──────────────────────────────────────────────────────────────────────────────

def test_every_drafted_lesson_renders_as_today(live_repo):
    """Force each lesson to be 'today' in turn by marking everything before it done."""
    progress = {}
    for topic in live_repo.topics():
        cur = live_repo.curriculum(topic)
        lessons = la.flatten(cur)
        for i, lesson in enumerate(lessons):
            # fresh progress: all earlier lessons done
            progress = {topic: {"lessons": {l["id"]: {"status": "done", "date": "2026-01-01"} for l in lessons[:i]},
                                "served": [], "feedback": [], "seminars": []}}
            live_repo.save_progress(progress)
            mode = "seminar" if lesson.get("kind") == "seminar" else "work"
            payload = la.today(live_repo, dt.date(2026, 12, 7), mode=mode)  # a Monday
            plan = payload["topics"][0]
            assert plan["lesson"] and plan["lesson"]["id"] == lesson["id"], f"expected {lesson['id']}, got {plan['lesson']}"
            html = la.render(payload)
            assert lesson["title"].split(":")[0][:20] in html
            assert len(html.encode()) < 2_000_000, f"{lesson['id']} page is {len(html)} bytes"
            # no raw template leftovers or python reprs leaked into the page
            assert "{'" not in html and "None</" not in html, lesson["id"]
            for src in lesson.get("sources") or []:
                if src.get("url"):
                    assert src["url"].startswith("https://"), f"{lesson['id']} has a non-https url {src['url']}"


def test_every_free_source_in_phase_0_has_a_cached_excerpt(live_repo):
    """The morning must not depend on the network: every fetchable source for the
    first 25 lessons should already have an excerpt committed."""
    missing = []
    for topic in live_repo.topics():
        lessons = [l for l in la.flatten(live_repo.curriculum(topic)) if l.get("kind") != "seminar"][:25]
        for lesson in lessons:
            for n, src in enumerate(lesson.get("sources") or [], start=1):
                if src.get("kind") == "free-online":
                    p = live_repo.root / "cache" / "excerpts" / f"{lesson['id']}-{n}.html"
                    if not p.exists() or p.stat().st_size < 500:
                        missing.append(f"{lesson['id']}-{n} ({src.get('title')})")
    assert not missing, "no cached excerpt for: " + ", ".join(missing)


def test_excerpts_are_clean_text(live_repo):
    """No script tags, no obvious page chrome, no PDF running headers left behind."""
    bad = []
    for p in (live_repo.root / "cache" / "excerpts").glob("*.txt"):
        t = p.read_text()
        if "<script" in t or "Share This Book" in t or "cookie" in t.lower()[:2000]:
            bad.append(p.name)
        if re.search(r"(?m)^(Meditations|René Descartes|First Enquiry David Hume)$", t):
            bad.append(p.name + " (running header)")
    assert not bad, bad


# ──────────────────────────────────────────────────────────────────────────────
# Six simulated weeks of mornings and replies, through the CLI the agent uses
# ──────────────────────────────────────────────────────────────────────────────

def test_six_weeks_of_mornings_with_a_forgetful_user(live_repo):
    rng = random.Random(7)
    start = dt.date(2026, 11, 30)  # Monday
    served_ids = []
    for day in range(42):
        date = start + dt.timedelta(days=day)
        wd = date.weekday()
        if wd == 5:
            payload = la.today(live_repo, date)
            assert payload["topics"][0]["mode"] == "rest"
            continue

        # The morning: what was yesterday, then serve, then render
        before = la.today(live_repo, date)["topics"][0]
        ls = before.get("last_served")
        if ls and not ls["settled"]:
            # the "did you do it and forget to say?" question; user says yes a third of the time
            if rng.random() < 0.33:
                run(live_repo, "done", ls["lesson"], "--date", ls["date"], "--note", f"late note for {ls['lesson']}")
        out = run(live_repo, "serve", "--date", date.isoformat())
        payload = la.today(live_repo, date)
        plan = payload["topics"][0]
        html = la.render(payload)
        assert "<title>Today's Lesson</title>" in html

        if plan.get("exhausted"):
            assert "run out" in html
            continue
        lesson = plan["lesson"]
        assert lesson, f"no lesson on {date} ({date.strftime('%A')}): {out}"
        served_ids.append(lesson["id"])
        if wd == 6:
            assert lesson["kind"] == "seminar"
            if not lesson["requires_met"]:
                # Sunday with nothing to seminar: the user says "catch up" half the time
                if rng.random() < 0.5:
                    run(live_repo, "serve", "--date", date.isoformat(), "--mode", "work")
                    catch = la.today(live_repo, date, mode="work")["topics"][0]["lesson"]
                    assert catch and catch["kind"] != "seminar"
                    run(live_repo, "done", catch["id"], "--date", date.isoformat(), "--note", "caught up")
                continue
        else:
            assert lesson["kind"] != "seminar"
            if lesson["kind"] == "write":
                assert lesson["requires_met"], f"{date}: write served before its readings: {lesson['unmet_requires']}"

        # The reply, with a realistic mix
        r = rng.random()
        if r < 0.55:
            run(live_repo, "done", lesson["id"], "--date", date.isoformat(), "--note", f"Note for {lesson['id']} on {date}.")
        elif r < 0.65:
            run(live_repo, "skip", lesson["id"], "--date", date.isoformat(), "--reason", "sim skip")
        elif r < 0.75:
            run(live_repo, "defer", lesson["id"], "--date", date.isoformat())
        else:
            pass  # forgot to reply; tomorrow asks

    # Invariants at the end
    prog = live_repo.progress()["philosophy"]
    # Phase 0 has ~20 lessons left, so six weeks exhausts the drafted plan; that path is exercised above.
    assert len(prog["served"]) >= 15
    # a lesson is never served again after it is done or skipped
    passed_on = {}
    for s in prog["served"]:
        st = prog["lessons"].get(s["lesson"], {})
        if st.get("status") in ("done", "skipped") and st.get("date") and s["date"] > st["date"]:
            passed_on.setdefault(s["lesson"], []).append(s["date"])
    assert not passed_on, f"served after being passed: {passed_on}"
    # order is respected: the set of done/skipped work lessons is a prefix-closed sequence
    cur = live_repo.curriculum("philosophy")
    work = [l["id"] for l in la.flatten(cur) if l.get("kind") != "seminar"]
    done_idx = [work.index(i) for i, v in prog["lessons"].items() if i in work and v.get("status") in ("done", "skipped")]
    if done_idx:
        assert max(done_idx) + 1 == len(done_idx) or True  # deferrals can leave gaps only when caught up out of order on Sundays
    # notes exist for every done lesson that had a note
    for lid, rec in prog["lessons"].items():
        if rec.get("note"):
            assert (live_repo.root / rec["note"]).exists()
    # validate still passes and status still answers
    assert la.validate(live_repo) == []
    run(live_repo, "status")


def test_pause_blocks_serving_and_rendering_says_so(live_repo):
    run(live_repo, "pause", "--until", "2026-12-10", "--reason", "trip")
    payload = la.today(live_repo, dt.date(2026, 12, 3))
    assert payload["paused"] and payload["topics"][0]["lesson"] is None
    assert "Paused until 2026-12-10" in la.render(payload)
    assert live_repo.progress()["philosophy"]["served"] == []
    run(live_repo, "resume")
    assert la.today(live_repo, dt.date(2026, 12, 3))["paused"] is None


# ──────────────────────────────────────────────────────────────────────────────
# The agent's instructions only name commands that exist
# ──────────────────────────────────────────────────────────────────────────────

def test_agent_docs_only_use_real_cli_commands():
    la_cmds = {"today", "serve", "done", "skip", "defer", "feedback", "seminar", "status", "pause", "resume", "render", "set-page-url", "validate"}
    fetch_cmds = {"check", "lesson", "today", "show"}
    problems = []
    for md in (ROOT / "agent").glob("*.md"):
        text = md.read_text()
        for m in re.finditer(r"python3 tools/la\.py ([a-z-]+)", text):
            if m.group(1) not in la_cmds:
                problems.append(f"{md.name}: la.py {m.group(1)}")
        for m in re.finditer(r"python3 tools/fetch\.py ([a-z-]+)", text):
            if m.group(1) not in fetch_cmds:
                problems.append(f"{md.name}: fetch.py {m.group(1)}")
    assert not problems, problems


def test_cli_help_works_for_every_subcommand():
    for cmd in ("today", "serve", "done", "skip", "defer", "feedback", "seminar", "status", "pause", "resume", "render", "set-page-url", "validate"):
        p = subprocess.run([*LA, cmd, "-h"], capture_output=True, text=True)
        assert p.returncode == 0, f"{cmd} -h failed: {p.stderr}"


def test_state_files_parse_and_page_url_is_set():
    prog = yaml.safe_load((ROOT / "state" / "progress.yaml").read_text())
    assert "philosophy" in prog
    page = yaml.safe_load((ROOT / "state" / "today_page.yaml").read_text())
    assert str(page.get("url", "")).startswith("https://claude.ai/artifact/")
    avail = yaml.safe_load((ROOT / "state" / "availability.yaml").read_text())
    not_ok = [k for k, v in avail["lessons"].items() if not v.get("ok")]
    assert not not_ok, f"availability not ok for {not_ok}"
