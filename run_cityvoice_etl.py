"""Run from the CityVoice root with its existing Python virtual environment.

Connection settings are read in a captured subprocess, then transferred in memory
over stdin. Passwords are not written to a file or printed to the console.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

MARKER = "CITYVOICE_SOURCE_SETTINGS="


def main():
    parser = argparse.ArgumentParser(description="Run CityVoice operational-to-warehouse ETL.")
    parser.add_argument("--check", action="store_true", help="Check connections and source tables without publishing data.")
    parser.add_argument("--validate", action="store_true", help="Read-only source quality and transformation validation.")
    parser.add_argument("--report", metavar="FILE.json", help="Write sanitized JSON and HTML quality reports.")
    parser.add_argument("--scope-district-id", type=int, help="Optional explicit district ID; default resolves Ma'in by name.")
    parser.add_argument("--full-refresh", action="store_true", help="Rebuild the full baseline after a restore or tracking reset.")
    options = parser.parse_args()
    if options.check and options.validate:
        parser.error("Choose --check or --validate.")
    if options.check and options.report:
        parser.error("Use --validate --report for a quality report.")
    if options.report and Path(options.report).suffix.lower()!=".json":
        parser.error("--report must end in .json")
    root = Path(__file__).resolve().parent
    source_manage = root / "operational_system/manage.py"
    destination_manage = root / "analytical_system/manage.py"
    if not source_manage.is_file() or not destination_manage.is_file():
        parser.error("Place this script in CityVoice, beside operational_system and analytical_system.")
    env = os.environ.copy()
    env.pop("DJANGO_SETTINGS_MODULE", None)
    env["PYTHONIOENCODING"] = "utf-8"
    code = (
        "import json; from django.conf import settings; "
        "print('" + MARKER + "' + json.dumps({k: settings.DATABASES['default'].get(k) "
        "for k in ('ENGINE','NAME','USER','PASSWORD','HOST','PORT','OPTIONS')}, default=str))"
    )
    source = subprocess.run(
        [sys.executable, str(source_manage), "shell", "-c", code],
        cwd=root, env=env, capture_output=True, text=True, encoding="utf-8",
    )
    lines = [line[len(MARKER):] for line in source.stdout.splitlines() if line.startswith(MARKER)]
    if source.returncode or len(lines) != 1:
        print("Could not read operational settings. Run the operational manage.py check command to inspect configuration.", file=sys.stderr)
        return 1
    try:
        config = json.loads(lines[0])
    except ValueError:
        print("Operational settings could not be decoded.", file=sys.stderr)
        return 1
    args = [sys.executable, str(destination_manage), "sync_cityvoice_warehouse", "--source-config-stdin"]
    if options.full_refresh: args.append("--full-refresh")
    if options.check:
        args.append("--check-only")
    if options.validate: args.append("--validate-only")
    if options.report: args.extend(["--report",options.report])
    if options.scope_district_id is not None: args.extend(["--scope-district-id",str(options.scope_district_id)])
    completed = subprocess.run(
        args, cwd=root, env=env, input=json.dumps(config),
        text=True, encoding="utf-8",
    )
    return completed.returncode


if __name__ == "__main__":
    sys.exit(main())
