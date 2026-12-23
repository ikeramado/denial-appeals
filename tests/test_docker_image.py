import json
import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
SYN = ROOT / "examples" / "synthetic"
FILES = ("answers.jsonl", "labels.jsonl", "history.jsonl")


def lines():
    return [ln.strip() for ln in DOCKERFILE.splitlines() if ln.strip()]


def rows(name):
    text = (SYN / name).read_text(encoding="utf-8")
    return [json.loads(ln) for ln in text.splitlines() if ln.strip()]


def exec_form(keyword):
    found = [ln for ln in lines() if ln.startswith(f"{keyword} ")]
    assert len(found) == 1
    args = json.loads(found[0][len(keyword) + 1 :])  # exec form: a JSON array
    assert isinstance(args, list) and all(isinstance(a, str) for a in args)
    return args


def value(args, flag):
    return args[args.index(flag) + 1]


def test_dockerfile_base_uv_and_user():
    ls = lines()
    assert ls[0] == "FROM python:3.12-slim"
    assert any(
        ln.startswith("COPY --from=ghcr.io/astral-sh/uv:0.11.29 ") for ln in ls
    )
    assert "RUN uv sync --frozen --no-dev" in ls
    users = [ln for ln in ls if ln.startswith("USER ")]
    assert users
    assert users[-1].split()[1] not in ("root", "0")
    assert ls.index(users[-1]) > ls.index("RUN uv sync --frozen --no-dev")


def test_default_command_runs_the_score_on_the_examples(tmp_path):
    args = exec_form("CMD")
    assert args[:3] == ["python3", "-m", "denial_appeals.eval.score"]
    assert "uv" not in args
    for flag, name in zip(("--answers", "--labels", "--history"), FILES):
        assert value(args, flag) == f"examples/synthetic/{name}"
    out = value(args, "--out")
    assert out.startswith("/tmp/")
    assert not [ln for ln in lines() if ln.startswith("ENTRYPOINT")]
    assert "sh" not in args and "-c" not in args
    # Run the CMD alone, as the image does, with python as the test's own
    # and the output in a temporary folder.
    here = str(tmp_path / "score")
    run = [sys.executable, *args[1:]]
    run[run.index("--out") + 1] = here
    done = subprocess.run(
        run, check=False, capture_output=True, text=True, cwd=ROOT,
    )
    assert done.returncode == 0, done.stderr
    report = tmp_path / "score" / "report.md"
    assert report.is_file()
    text = report.read_text(encoding="utf-8")
    assert "## Results" in text
    assert done.stdout == text


def test_bad_input_exits_non_zero_and_prints_the_refusal(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text("not json\n", encoding="utf-8")
    argv = [sys.executable, "-m", "denial_appeals.eval.score", "--answers", str(bad)]
    argv += ["--labels", str(SYN / "labels.jsonl"), "--history", str(SYN / "history.jsonl")]
    argv += ["--out", str(tmp_path / "out")]
    done = subprocess.run(argv, check=False, capture_output=True, text=True)
    assert done.returncode != 0
    assert "refused" in done.stderr
    assert "bad.jsonl" in done.stderr


def test_examples_are_invented_and_cover_each_status():
    answers = rows("answers.jsonl")
    labels = rows("labels.jsonl")
    ids = [r["case_id"] for r in answers] + [r["case_id"] for r in labels]
    assert all(i.startswith("SYN") for i in ids)
    assert len(answers) >= 40
    assert len(labels) >= 40
    assert any(r["status"] == "excluded" for r in answers)
    assert any(r["status"] == "failed" for r in answers)
    assert any(r.get("answer") == "not_enough_information" for r in answers)


def test_dockerfile_copies_the_web_app_and_exposes_the_port():
    ls = lines()
    assert "COPY src ./src" in ls  # holds web/templates and web/static
    assert "COPY examples ./examples" in ls  # holds examples/demo
    assert (ROOT / "src/denial_appeals/web/templates").is_dir()
    assert (ROOT / "src/denial_appeals/web/static").is_dir()
    assert (ROOT / "examples/demo").is_dir()
    assert "EXPOSE 8000" in ls
    assert exec_form("CMD")[:3] == ["python3", "-m", "denial_appeals.eval.score"]


def compose_text():
    return (ROOT / "compose.yaml").read_text(encoding="utf-8")


def service_block(text, name):
    """The lines of one service of a compose file, without the comment lines."""
    lines = text.splitlines()
    start = lines.index(f"  {name}:") + 1
    block = []
    for line in lines[start:]:
        if line.strip() and not line.startswith("   "):
            break
        if line.strip() and not line.strip().startswith("#"):
            block.append(line.rstrip())
    return block


def test_compose_has_the_app_and_its_worker_with_the_safe_settings():
    ls = [ln.rstrip() for ln in compose_text().splitlines() if ln.strip()]
    assert ls[0] == "services:"
    # Two services: the lines indented two spaces are `app` and `worker`.
    services = [ln for ln in ls if ln.startswith("  ") and not ln.startswith("   ")]
    assert services == ["  app:", "  worker:"]
    assert "    build: ." in ls
    assert '    command: ["python", "-m", "denial_appeals.web", "--host", "0.0.0.0"]' in ls
    ports = ls[ls.index("    ports:") + 1 :][:1]
    assert ports == ['      - "127.0.0.1:${APP_PORT:-8000}:8000"']
    assert len([ln for ln in ls if ":8000\"" in ln]) == 1
    env = ls[ls.index("    environment:") + 1 :][:1]
    assert env == ["      DENIAL_APPEALS_HOME: /data"]
    vols = ls[ls.index("    volumes:") + 1 :][:1]
    assert vols == ["      - ./denial-appeals-data:/data"]
    lowered = compose_text().lower()
    for word in ("api_key", "anthropic", "secret", "token", "sk-"):
        assert word not in lowered


def test_start_files_run_compose_wait_open_and_explain_failures():
    for name, opener in (("start.sh", "xdg-open"), ("start.bat", 'start ""')):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "docker compose up -d --build" in text, name
        assert "http://127.0.0.1:" in text, name
        assert "120" in text, name
        assert "docker compose logs app" in text, name
        assert opener in text, name
        assert "Docker is not installed" in text, name
        assert "Docker is not running" in text, name
        assert "APP_PORT" in text, name
        lowered = text.lower()
        for word in ("api_key", "anthropic", "sk-"):
            assert word not in lowered, name
    assert "open " in (ROOT / "start.sh").read_text(encoding="utf-8")
    bat = (ROOT / "start.bat").read_text(encoding="utf-8")
    assert "if not defined APP_PORT set APP_PORT=8000" in bat
    assert "set URL=http://127.0.0.1:8000" in bat
    assert 'if not "%APP_PORT%"=="8000" set URL=http://127.0.0.1:%APP_PORT%' in bat
    assert 'start "" "%URL%"' in bat
    assert bat.count("port %APP_PORT% is not used") == 2


STRICT_DOCKER = (
    'echo "docker $*" >> "$LOG"\n'
    '[ "$*" = "compose up -d --build" ] || exit 1'
)


def stub_run(tmp_path, curl_ok, system="Linux", docker=STRICT_DOCKER, extra=None):
    """Run start.sh with stub docker, curl, sleep, uname and one opener; return the result and the logs."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "log"
    # Only the opener of the stubbed system is stubbed; a real /usr/bin/open may exist on Linux.
    opener = "open" if system == "Darwin" else "xdg-open"
    body = {
        "docker": docker,
        "curl": 'echo "curl $*" >> "$LOG"\n' + ("exit 0" if curl_ok else "exit 1"),
        "sleep": "exit 0",
        "uname": f'echo "{system}"',
        opener: f'echo "{opener} $*" >> "$LOG"',
    }
    for name, text in body.items():
        f = stubs / name
        f.write_text("#!/bin/sh\n" + text + "\n", encoding="utf-8")
        f.chmod(0o755)
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "LOG": str(log), **(extra or {})}
    done = subprocess.run(
        ["sh", str(ROOT / "start.sh")], env=env, capture_output=True, text=True,
        check=False, timeout=60,
    )
    entries = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return done, entries


def test_start_sh_gives_up_after_the_limit_and_says_what_to_check(tmp_path):
    done, entries = stub_run(tmp_path, curl_ok=False)
    assert done.returncode != 0
    curls = [e for e in entries if e.startswith("curl ")]
    assert len(curls) == 60  # 120 seconds in steps of 2
    assert all("--max-time" in e for e in curls)
    assert not [e for e in entries if "open " in e]
    assert "docker compose logs app" in done.stdout


def test_start_sh_opens_the_browser_when_the_app_answers(tmp_path):
    # The docker stub accepts only `compose up -d --build`: bringing the app up
    # needs no other docker command.
    done, entries = stub_run(tmp_path, curl_ok=True)
    assert done.returncode == 0, done.stdout
    assert entries[0] == "docker compose up -d --build"
    assert [e for e in entries if e.startswith("docker ")] == [entries[0]]
    assert "xdg-open http://127.0.0.1:8000" in entries
    assert len([e for e in entries if e.startswith("curl ")]) == 1


def test_start_sh_uses_another_port_for_compose_the_wait_the_browser_and_the_advice(tmp_path):
    docker = 'echo "docker $* APP_PORT=$APP_PORT" >> "$LOG"'
    done, entries = stub_run(tmp_path, curl_ok=True, docker=docker, extra={"APP_PORT": "8010"})
    assert done.returncode == 0, done.stdout
    assert entries[0] == "docker compose up -d --build APP_PORT=8010"
    assert next(e for e in entries if e.startswith("curl ")).endswith("http://127.0.0.1:8010")
    assert "xdg-open http://127.0.0.1:8010" in entries
    assert "8000" not in done.stdout + "".join(entries)
    failed = tmp_path / "failed"
    failed.mkdir()
    docker = 'echo "docker $*" >> "$LOG"\n[ "$1" = "info" ]'
    done, _ = stub_run(failed, curl_ok=True, docker=docker, extra={"APP_PORT": "8010"})
    assert done.returncode != 0
    assert "port 8010" in done.stdout


def test_start_sh_runs_as_a_program_from_another_folder(tmp_path):
    assert (ROOT / "start.sh").stat().st_mode & 0o111
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "log"
    body = {
        "docker": STRICT_DOCKER,
        "curl": 'echo "curl $*" >> "$LOG"',
        "xdg-open": 'echo "xdg-open $*" >> "$LOG"',
    }
    for name, text in body.items():
        f = stubs / name
        f.write_text("#!/bin/sh\n" + text + "\n", encoding="utf-8")
        f.chmod(0o755)
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "LOG": str(log)}
    done = subprocess.run(
        [str(ROOT / "start.sh")], env=env, cwd=tmp_path, capture_output=True,
        text=True, check=False, timeout=60,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    entries = log.read_text(encoding="utf-8").splitlines()
    assert entries[0] == "docker compose up -d --build"
    assert "xdg-open http://127.0.0.1:8000" in entries


def test_start_sh_says_docker_is_not_running(tmp_path):
    done, entries = stub_run(tmp_path, curl_ok=True, docker='echo "docker $*" >> "$LOG"\nexit 1')
    assert done.returncode != 0
    assert "Docker is not running" in done.stdout
    assert "docker info" in entries
    assert not [e for e in entries if e.startswith("curl ")]


def test_start_sh_says_to_check_the_port_when_compose_fails(tmp_path):
    docker = 'echo "docker $*" >> "$LOG"\n[ "$1" = "info" ]'
    done, entries = stub_run(tmp_path, curl_ok=True, docker=docker)
    assert done.returncode != 0
    assert "port 8000" in done.stdout
    assert "Docker is not running" not in done.stdout
    assert not [e for e in entries if e.startswith("curl ")]


def test_start_sh_opens_the_browser_with_open_on_a_mac(tmp_path):
    done, entries = stub_run(tmp_path, curl_ok=True, system="Darwin")
    assert done.returncode == 0, done.stdout
    assert "open http://127.0.0.1:8000" in entries


def test_start_bat_bounds_each_try_and_the_whole_wait():
    text = (ROOT / "start.bat").read_text(encoding="utf-8")
    assert "-TimeoutSec 5" in text
    assert "if %WAITED% GEQ 120 goto failed" in text
    assert "set /a WAITED+=2" in text


def run_start_in_home(tmp_path, make_data=None):
    """Run a copy of start.sh in its own folder; the docker stub logs the folder mode and the ids."""
    home = tmp_path / "home"
    home.mkdir()
    if make_data is not None:
        data = home / "denial-appeals-data"
        data.mkdir()
        data.chmod(make_data)
    script = home / "start.sh"
    script.write_text((ROOT / "start.sh").read_text(encoding="utf-8"), encoding="utf-8")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "log"
    body = {
        "docker": 'echo "docker $* $(ls -ld denial-appeals-data | cut -c1-10) $APP_UID:$APP_GID" >> "$LOG"',
        "curl": "exit 0",
        "xdg-open": "exit 0",
    }
    for name, text in body.items():
        f = stubs / name
        f.write_text("#!/bin/sh\n" + text + "\n", encoding="utf-8")
        f.chmod(0o755)
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "LOG": str(log)}
    done = subprocess.run(
        ["sh", str(script)], env=env, cwd=tmp_path, capture_output=True,
        text=True, check=False, timeout=60,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return home, log.read_text(encoding="utf-8").splitlines()


def test_start_sh_makes_a_missing_data_folder_private_before_compose(tmp_path):
    home, entries = run_start_in_home(tmp_path)
    assert entries == [f"docker compose up -d --build drwx------ {os.getuid()}:{os.getgid()}"]
    assert (home / "denial-appeals-data").is_dir()


def test_start_sh_leaves_an_existing_data_folder_as_it_is(tmp_path):
    home, entries = run_start_in_home(tmp_path, make_data=0o755)
    assert entries == [f"docker compose up -d --build drwxr-xr-x {os.getuid()}:{os.getgid()}"]
    assert stat.S_IMODE((home / "denial-appeals-data").stat().st_mode) == 0o755


def test_start_sh_does_not_open_the_data_folder_to_everyone():
    text = (ROOT / "start.sh").read_text(encoding="utf-8")
    assert "chmod" not in text
    assert "mkdir -m 700 denial-appeals-data" in text


def test_compose_runs_as_the_user_of_the_start_file():
    ls = [ln.rstrip() for ln in compose_text().splitlines()]
    assert '    user: "${APP_UID:-10001}:${APP_GID:-10001}"' in ls


def test_dockerignore_and_dockerfile_copies():
    ignore = {
        ln.strip()
        for ln in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    }
    for entry in ("data/", ".git", ".venv", ".env", ".env.*"):
        assert entry in ignore
    lowered = DOCKERFILE.lower()
    for word in ("api_key", "anthropic", "secret", "token", ".env"):
        assert word not in lowered
    copies = [ln.split() for ln in lines() if ln.startswith("COPY ") and "--from" not in ln]
    assert copies
    for parts in copies:
        for src in parts[1:-1]:
            assert (ROOT / src).exists(), src


def test_worker_has_the_image_user_and_data_of_app_and_no_port():
    app = service_block(compose_text(), "app")
    worker = service_block(compose_text(), "worker")
    assert "    image: denial-appeals-app" in app
    assert "    image: denial-appeals-app" in worker
    assert '    command: ["python", "-m", "denial_appeals.work"]' in worker
    for line in (
        '    user: "${APP_UID:-10001}:${APP_GID:-10001}"',
        "      DENIAL_APPEALS_HOME: /data",
        "      - ./denial-appeals-data:/data",
    ):
        assert line in app and line in worker
    assert not [ln for ln in worker if "ports" in ln or "8000" in ln or "build" in ln]
    assert "    ports:" in app
    # Only `app` builds the image, so the worker must not look for it in a registry.
    assert "    build: ." in app
    assert "    pull_policy: never" in worker


def test_clinic_compose_has_a_test_record_system_on_the_local_port_only():
    text = (ROOT / "compose.clinic.yaml").read_text(encoding="utf-8")
    ehr = service_block(text, "ehr")
    assert "    image: hapiproject/hapi:${HAPI_TAG:-latest}" in ehr
    ports = ehr[ehr.index("    ports:") + 1 :][:1]
    assert ports == ['      - "127.0.0.1:8080:8080"']
    assert len([ln for ln in text.splitlines() if "8080" in ln and not ln.strip().startswith("#")]) == 1
    assert "      hapi.fhir.fhir_version: R4" in ehr
    assert [ln for ln in text.splitlines() if ln.startswith("  ") and ln.endswith(":")
            and not ln.startswith("   ")] == ["  ehr:"]


def test_start_sh_refuses_a_port_that_is_not_1_to_65535_and_starts_nothing(tmp_path):
    for i, bad in enumerate(("abc", "0", "08", "65536", "123456", "8010; touch x", "", "-1")):
        sub = tmp_path / str(i)
        sub.mkdir()
        done, entries = stub_run(sub, curl_ok=True, extra={"APP_PORT": bad})
        if bad == "":
            # An empty value counts as not set: the default port is used.
            assert done.returncode == 0, bad
            continue
        assert done.returncode != 0, bad
        assert "APP_PORT must be a number from 1 to 65535" in done.stdout, bad
        assert entries == [], bad  # no docker, no curl, no browser


def test_start_sh_accepts_the_edges_of_the_port_range(tmp_path):
    for i, good in enumerate(("1", "65535", "8010")):
        sub = tmp_path / str(i)
        sub.mkdir()
        done, entries = stub_run(sub, curl_ok=True, extra={"APP_PORT": good})
        assert done.returncode == 0, good
        assert f"xdg-open http://127.0.0.1:{good}" in entries


def test_start_bat_checks_the_port_before_any_line_uses_it():
    # cmd does not run here, so this reads the file. It was run by hand in cmd on Windows on
    # 2026-12-23: unset and 8010 passed the check and went on to look for Docker; `abc`,
    # `8010 & echo INJECTED`, `0`, `65536` and `100000000000` were refused, and nothing ran.
    bat = (ROOT / "start.bat").read_text(encoding="utf-8")
    check = bat.index('findstr /r /c:"^APP_PORT=[1-9][0-9]*$"')
    assert "if errorlevel 1 goto badport" in bat[check:]
    assert "if %APP_PORT% GTR 65535 goto badport" in bat
    # The first line that expands %APP_PORT% comes after the check, and the check itself does not.
    first_use = bat.index("%APP_PORT%")
    assert bat.index("GTR 65535") <= first_use + len("%APP_PORT% GTR 65535")
    assert bat.index("set URL=") > bat.index("GTR 65535")
    assert ":badport\necho APP_PORT must be a number from 1 to 65535" in bat.replace("\r\n", "\n")


def test_start_sh_brings_the_app_up_then_waits_then_opens_the_browser(tmp_path):
    # The first two answers fail and the third succeeds: the opener comes after all three tries.
    curl = 'echo "curl $*" >> "$LOG"\n[ "$(grep -c "^curl " "$LOG")" -ge 3 ]'
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "log"
    body = {
        "docker": 'echo "docker $*" >> "$LOG"',
        "curl": curl,
        "sleep": "exit 0",
        "uname": "echo Linux",
        "xdg-open": 'echo "xdg-open $*" >> "$LOG"',
    }
    for name, text in body.items():
        f = stubs / name
        f.write_text("#!/bin/sh\n" + text + "\n", encoding="utf-8")
        f.chmod(0o755)
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "LOG": str(log)}
    done = subprocess.run(
        ["sh", str(ROOT / "start.sh")], env=env, capture_output=True, text=True,
        check=False, timeout=60,
    )
    assert done.returncode == 0, done.stdout
    entries = log.read_text(encoding="utf-8").splitlines()
    assert [e.split()[0] for e in entries] == ["docker", "curl", "curl", "curl", "xdg-open"]


def test_start_bat_brings_the_app_up_then_waits_then_opens_the_browser():
    bat = (ROOT / "start.bat").read_text(encoding="utf-8")
    up = bat.index("docker compose up -d --build")
    wait = bat.index("Invoke-WebRequest")
    opened = bat.index('start "" "%URL%"')
    assert up < wait < opened
