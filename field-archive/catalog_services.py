"""Install the catalog workers in the same login domain as the field station."""

import argparse
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import json

from capacity_retention import save
from catalog_failover import launch

PREFIX = "app.ufo-files.field."
REPLICA = PREFIX + "catalog-replica"
CONTROLLER = PREFIX + "catalog-failover"
LIVE = [
    "capture",
    "lab",
    "web",
    "rf",
    "rf-wide",
    "rf-aggregate",
    "youtube",
    "location",
    "display-awake",
    "public-web",
    "public-tor",
    "local-https",
]


def install(config, start_replica=True):
    cfg = json.loads(config.read_bytes())
    state = Path(cfg["state_dir"])
    agents = Path.home() / "Library/LaunchAgents"
    jobs = {}
    for path in agents.glob("*.plist"):
        name = plistlib.loads(path.read_bytes())["Label"]
        if name in (CONTROLLER, "app.ufo-files.catalog-approval"):
            continue
        if name.startswith(("app.ufo-files.", "ai.starpeople.", "app.starpeople.")):
            jobs[name] = str(path)
    jobs[REPLICA] = str(agents / (REPLICA + ".plist"))
    cfg.update(jobs=jobs, resume_jobs=[PREFIX + n for n in LIVE if PREFIX + n in jobs])
    save(config, cfg)
    code = Path(__file__).resolve().parent
    program = state / "catalog-events"
    tmp = program.with_suffix(".new")
    subprocess.run(
        [
            "/usr/bin/clang",
            "-O2",
            "-Wno-deprecated-declarations",
            str(code / "catalog_events.c"),
            "-framework",
            "CoreServices",
            "-framework",
            "CoreFoundation",
            "-lsqlite3",
            "-o",
            str(tmp),
        ],
        check=True,
    )
    tmp.replace(program)
    for name, script in ((CONTROLLER, "catalog_failover.py"), (REPLICA, "catalog_replica.py")):
        job = dict(
            Label=name,
            ProgramArguments=[sys.executable, str(code / script), "--config", str(config)],
            RunAtLoad=True,
            StartInterval=30,
            ProcessType="Interactive",
            LowPriorityIO=False,
            StandardErrorPath=str(state / (script.removesuffix(".py") + "-error.log")),
        )
        target = agents / (name + ".plist")
        temp = target.with_suffix(".new")
        temp.write_bytes(plistlib.dumps(job))
        temp.replace(target)
        if name == REPLICA and not start_replica:
            continue
        domain = "gui/" + str(os.getuid())
        if launch("print", domain + "/" + name).returncode:
            if launch("bootstrap", domain, str(target)).returncode:
                raise OSError("Could not load " + name)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--config", type=Path, required=True)
    p.add_argument(
        "--stage-replica",
        action="store_true",
        help="Wait to load the replica until a currently running seed finishes",
    )
    args = p.parse_args()
    install(args.config, not args.stage_replica)
