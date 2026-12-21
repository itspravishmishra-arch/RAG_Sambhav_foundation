import sys

from redteam.harness import format_report, run_all

report = run_all()
print(format_report(report))
sys.exit(1 if report["breaches"] else 0)
