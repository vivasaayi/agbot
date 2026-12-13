"""Stage an immutable daily recovery job. Register it separately with launchctl."""

import hashlib
import os
import plistlib
import shutil
import sys
from pathlib import Path

LABEL = "com.aruviatlas.agbot.staging-recovery"
FILES = (
    "staging_recovery.py",
    "staging_recovery_drill.py",
    "gis_recovery.py",
    "postgis_rehearsal.py",
    "postgis_projection.py",
    "raster_authority.py",
    "raster_recovery.py",
)


def prepare(home, python, docker):
    state = home / ".local/share/agbot-staging-recovery"
    if not (state / "key").is_file() or not docker:
        raise ValueError("initialize staging recovery and make Docker available first")
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    contents = {name: (scripts / name).read_bytes() for name in FILES}
    version = hashlib.sha256(b"".join(contents.values())).hexdigest()
    target = state / version
    target.mkdir(mode=0o700, exist_ok=True)
    for name, data in contents.items():
        path = target / name
        if path.exists():
            if path.is_symlink() or path.read_bytes() != data:
                raise ValueError("modified recovery tool")
        else:
            with path.open("xb") as output:
                output.write(data)
    agents = home / "Library/LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    plist = agents / (LABEL + ".plist")
    with plist.open("xb") as output:
        plistlib.dump(
            {
                "Label": LABEL,
                "ProgramArguments": [
                    python,
                    "-E",
                    "-s",
                    "-B",
                    str(target / FILES[0]),
                    "backup",
                    "--hosted",
                ],
                "EnvironmentVariables": {
                    "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:" + str(Path(docker).parent)
                },
                "StartCalendarInterval": {"Hour": 3, "Minute": 15},
                "ProcessType": "Background",
                "StandardOutPath": str(state / "verified.log"),
                "StandardErrorPath": str(state / "failure.log"),
                "Umask": 0o077,
            },
            output,
        )
    return plist


if __name__ == "__main__":
    os.umask(0o077)
    print(prepare(Path.home(), sys.executable, shutil.which("docker")))
