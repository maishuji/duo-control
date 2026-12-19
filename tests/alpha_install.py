"""Exercise the local alpha installer without launching it or writing to HOME."""

import filecmp
import os
from pathlib import Path
import subprocess
import sys
import tempfile


APP = "io.github.duo_control.DuoControl.Alpha"


def main(target):
    artifact = target / "release/duo-control-gui"
    with tempfile.TemporaryDirectory() as directory:
        stage = Path(directory)
        prefix = "/opt/Duo Alpha"
        base = stage / prefix.lstrip("/")
        binary = base / "bin/duo-control-alpha"
        entry = base / f"share/applications/{APP}.desktop"
        icon = base / f"share/icons/hicolor/scalable/apps/{APP}.svg"
        other = base / "bin/duo-control-gui"
        other.parent.mkdir(parents=True)
        other.write_text("unrelated")
        # Never inherit user overrides of the executable or destination paths.
        env = {"PATH": os.environ["PATH"], "HOME": directory}
        make = ["make", "-s", "-o", "build", f"DESTDIR={stage}", f"PREFIX={prefix}",
                f"CARGO_TARGET_DIR={target}"]
        for _ in range(2):
            subprocess.run([*make, "install"], check=True, env=env)
            subprocess.run(["desktop-file-validate", entry], check=True, env=env)
            assert f'Exec="{prefix}/bin/duo-control-alpha"' in entry.read_text().splitlines()
            assert directory not in entry.read_text()
            assert os.access(binary, os.X_OK) and filecmp.cmp(binary, artifact, shallow=False)
            assert icon.stat().st_size > 0
        for _ in range(2):
            subprocess.run([*make, "uninstall"], check=True, env=env)
        assert [p for p in base.rglob("*") if p.is_file()] == [other]
        assert other.read_text() == "unrelated"
    print("PASS: staged alpha installation, upgrade, launcher and removal")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
