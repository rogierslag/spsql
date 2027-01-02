"""Collect notices from the dependencies used by each release build."""

import json
from pathlib import Path
import re
import shutil
import subprocess
import sys


target_triple, staging_dir = sys.argv[1:]
staging = Path(staging_dir)
notice = re.compile(r"^(licen[cs]e|notices?|copyright|copying|unlicense)([.-]|$)", re.I)


def output(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def collect(client, name, source):
    destination = staging / client / "licenses" / name
    files = [p for p in source.rglob("*") if notice.match(p.name) and p.is_file()]
    if not any(p.parent == source for p in files):
        raise SystemExit(f"Missing licence for {name} in {source}")
    for path in files:
        target = destination / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)


for client in ("go", "rust"):
    directory = staging / client / "licenses"
    directory.mkdir(parents=True)
    shutil.copyfile("go/postgres-copyright.txt", directory / "PostgreSQL.txt")

goroot = Path(output("go", "env", "GOROOT", cwd="go"))
shutil.copyfile(goroot / "LICENSE", staging / "go/licenses/Go.txt")
module_format = "{{with .Module}}{{if not .Main}}{{.Path}}@{{.Version}} {{.Dir}}{{end}}{{end}}"
modules = output("go", "list", "-deps", "-f", module_format, ".", cwd="go")
for module in sorted(set(modules.splitlines()) - {""}):
    name, directory = module.split(" ", 1)
    collect("go", name, Path(directory))

sysroot = Path(output("rustc", "--print", "sysroot"))
shutil.copyfile(sysroot / "share/doc/rust/COPYRIGHT-library.html", staging / "rust/licenses/Rust.html")
metadata = json.loads(output("cargo", "metadata", "--locked", "--format-version", "1",
                             "--filter-platform", target_triple, cwd="rust"))
for package in metadata["packages"]:
    if package["id"] != metadata["resolve"]["root"]:
        collect("rust", f"{package['name']}-{package['version']}", Path(package["manifest_path"]).parent)
