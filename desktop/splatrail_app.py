"""Start Splatrail. `splatrail_app.py --worker <job_dir>` runs one job instead (the window starts those)."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--worker":
        from splatrail.core import worker
        worker.main(sys.argv[2])
        return 0
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        from splatrail import selftest
        return selftest.run(sys.argv[2])
    from splatrail import ui
    return ui.main(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
