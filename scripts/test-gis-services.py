"""Verify SQLite worker exclusivity and optional live browser acceptance on test data."""

import argparse
import os
import re
import secrets
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

BINARY = Path(os.environ.get("AGBOT_HUB_BINARY", "target/debug/geo_hub")).resolve()


@contextmanager
def server(root, env):
    log = root / "server.log"
    with (
        log.open("w") as logs,
        subprocess.Popen(
            [BINARY], cwd=root, env=env, stdout=logs, stderr=logs
        ) as child,
    ):
        try:
            for _ in range(200):
                match = re.search(
                    r"geo_hub listening.*?127\.0\.0\.1:(\d+)", log.read_text()
                )
                if child.poll() is not None:
                    raise RuntimeError("test server exited during startup")
                if match:
                    yield f"http://127.0.0.1:{match[1]}", child
                    return
                time.sleep(0.1)
            raise TimeoutError("test server failed to start")
        finally:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            if env["GEO_HUB__BOOTSTRAP__ACCESS_CODE"] in log.read_text():
                raise RuntimeError("bootstrap credential found in test log")


def verify(weather, drone, history, workers):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        code = secrets.token_hex(24)
        env = {
            "PATH": os.environ["PATH"],
            "RUST_LOG": "geo_hub=info",
            "RUNTIME_MODE": "SIMULATION",
            "GEO_HUB__RUNTIME_MODE": "simulation",
            "GEO_HUB__DATA_ROOT": str(root / "data"),
            "GEO_HUB__DATABASE_URL": f"sqlite://{root}/hub.db?mode=rwc",
            "GEO_HUB__BIND_ADDRESS": "127.0.0.1:0",
            "GEO_HUB__WORKSPACE_WEB_ROOT": str(Path("geo_hub/web").resolve()),
            "GEO_HUB__BOOTSTRAP__ACCESS_CODE": code,
            "GEO_HUB__BOOTSTRAP__SEED_DEMO": "false",
            "GEO_HUB__SECURITY__REQUIRE_SESSION": "true",
            "GEO_HUB__PIPELINE__ENABLED": "true",
            "GEO_HUB__PIPELINE__CONCURRENCY": "3",
        }
        with server(root, env):
            duplicate = subprocess.run(
                [BINARY],
                cwd=root,
                env=env,
                capture_output=True,
                timeout=12,
                check=False,
            )
            if duplicate.returncode == 0 or b"exclusively lock" not in duplicate.stderr:
                raise RuntimeError("second server did not refuse an active queue")
        with server(root, env):
            print("Worker lock released after shutdown and reacquired")
        if workers:
            from worker_recovery_check import verify_recovery

            verify_recovery(root, env, server)
        if history:
            from history_load_check import check_history

            with server(root, {**env, "GEO_HUB__PIPELINE__ENABLED": "false"}) as (
                url,
                _,
            ):
                check_history(url, root)
        if drone:
            from drone_capture_check import check_capture, check_recovery

            token = secrets.token_hex(32)
            with server(
                root,
                {
                    **env,
                    "GEO_HUB__PIPELINE__ENABLED": "false",
                    "GEO_HUB__SECURITY__ADMIN_TOKEN": token,
                },
            ) as (url, _):
                check_capture(url, root, token)
            check_recovery(root)
        if weather:
            env["GEO_HUB__PIPELINE__ENABLED"] = "false"
            with server(root, env) as (url, _):
                subprocess.run(
                    ["node", "scripts/test-farmer-browser.cjs"],
                    check=True,
                    timeout=140,
                    env={
                        **os.environ,
                        "AGBOT_TEST_DISPOSABLE": "1",
                        "AGBOT_LIVE_WEATHER": "1",
                        "AGBOT_TEST_URL": url,
                        "AGBOT_TEST_ACCESS_CODE": code,
                    },
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-weather", action="store_true")
    parser.add_argument("--drone-capture", action="store_true")
    parser.add_argument("--history-load", action="store_true")
    parser.add_argument("--worker-recovery", action="store_true")
    args = parser.parse_args()
    verify(
        args.live_weather, args.drone_capture, args.history_load, args.worker_recovery
    )
