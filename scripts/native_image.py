"""Collect local BuildKit and image observations on the GitHub runner."""

import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time

ARCHES = {"amd64": ("X64", "x86_64", 62), "arm64": ("ARM64", "aarch64", 183)}
TAG = "dev-container:test"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def save(path, obj):
    path.write_text(json.dumps(obj, indent=2))


def builder(arch, root):
    runner, machine, _ = ARCHES[arch]
    require(os.environ["RUNNER_ARCH"] == runner and run("uname", "-m") == machine, "host")
    require(not os.getenv("DOCKER_HOST") and run("docker", "context", "show") == "default"
            and run("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
            == "unix:///var/run/docker.sock", "remote Docker")
    server = run("docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}")
    require(server == "linux/" + arch, server)
    name = os.environ["BUILDER"]
    info = run("docker", "buildx", "inspect", name, "--bootstrap")
    print(info)
    nodes = re.findall(r"^Name:\s+(\S+)", info, re.M)
    require(nodes == [name, name + "0"] and re.findall(r"^Endpoint:\s+(\S+)", info, re.M)
            in (["default"], ["unix:///var/run/docker.sock"]) and "docker-container" in info, "builder")
    base = Path(".devcontainer/Dockerfile").read_text().split("FROM ")[1].split()[0]
    raw = subprocess.check_output(["docker", "buildx", "imagetools", "inspect", "--raw", base])
    manifests = {m["platform"]["architecture"]: m["digest"] for m in json.loads(raw)["manifests"]
                 if m["platform"]["os"] == "linux"}
    require(ARCHES.keys() <= manifests.keys(), "base platforms")
    save(root / "native.json", dict(builder=name, node=nodes[1], inspect=info, server=server,
         runner=runner, machine=machine, arch=arch, base=base, manifests=manifests,
         index=hashlib.sha256(raw).hexdigest(), docker=run("docker", "version"),
         buildx=run("docker", "buildx", "version"), python=run("python3", "-V"),
         label="ubuntu-24.04-arm" if arch == "arm64" else "ubuntu-24.04"))


def check_elf(header, arch):
    require(header[:6] == b"\x7fELF\x02\x01" and len(header) >= 20
            and int.from_bytes(header[18:20], "little") == ARCHES[arch][2], "wrong ELF")


def image(arch, root):
    data = json.loads((root / "native.json").read_text())
    meta = json.loads(os.environ["BUILD_METADATA"])
    ref = meta["buildx.build.ref"]
    require(ref.split("/")[:2] == [data["builder"], data["node"]], ref)
    inspect = json.loads(run("docker", "image", "inspect", TAG))[0]
    platform = inspect["Os"] + "/" + inspect["Architecture"]
    require(platform == "linux/" + arch and inspect["Id"] == meta["containerimage.config.digest"], platform)
    cmd = ["docker", "run", "--rm", TAG]
    require(run(*cmd, "uname", "-m") == ARCHES[arch][1], "container")
    binaries = {}
    for tool in ("actionlint", "ghalint", "hadolint", "shellcheck", "aws", "node", "python3.14", "rg"):
        path, header = run(*cmd, "python3.14", "-c",
                           "import os,shutil,sys; p=os.path.realpath(shutil.which(sys.argv[1])); "
                           "print(p,open(p,'rb').read(20).hex())", tool).split()
        check_elf(bytes.fromhex(header), arch)
        binaries[tool] = [path, header]
    rpms = run(*cmd, "rpm", "-qa", "--qf", "%{NAME} %{VERSION}-%{RELEASE} %{ARCH}\\n")
    inventory = run(*cmd, "python3.14", "-c", """
import json, locale
from pathlib import Path
locale.setlocale(locale.LC_ALL, "en_US.UTF-8")
packages = {}
for base in ("/opt/node", "/usr/local/lib", "/root/.local/share/pipx", "/usr/lib", "/usr/lib64"):
    for path in Path(base).rglob("*"):
        if path.name == "package.json" and "node_modules" in path.parts:
            if path.parent.parent.name != "node_modules" and not path.parent.parent.name.startswith("@"):
                continue
            pkg = json.loads(path.read_text())
            packages[str(path)] = [pkg.get("name"), pkg.get("version")]
        elif path.name.endswith((".dist-info", ".node", ".so")):
            packages[str(path)] = path.name
print(json.dumps(packages))
""")
    save(root / "inventory.json", json.loads(inventory))
    data.update(platform=platform, image=inspect["Id"], size=inspect["Size"], ref=ref,
                binaries=binaries, rpms=sorted(rpms.splitlines()), container=ARCHES[arch][1])
    if os.getenv("BENCHMARK") == "true":
        start = time.monotonic()
        with (root / "warm.log").open("w") as log:
            subprocess.run(["docker", "buildx", "build", "--builder", data["builder"], "--progress=plain",
                            "--platform", platform, "--load", "-t", "dev-container:warm",
                            "-f", ".devcontainer/Dockerfile", "."], stderr=log, check=True)
        data.update(warm_seconds=time.monotonic() - start, cache=run("docker", "buildx", "du", "--builder", data["builder"]))
        log = (root / "warm.log").read_text()
        print(log)
        require(re.search(r"(?m)^#\d+ CACHED$", log), "no local cache hit")
    print(json.dumps({k: v for k, v in data.items() if k != "rpms"}))
    save(root / "native.json", data)


def report(arch, root):
    env = os.environ
    pr = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text()).get("pull_request", {})
    sha = run("git", "-C", env["GITHUB_WORKSPACE"], "rev-parse", "HEAD")
    require(sha == env["GITHUB_SHA"], sha)
    evidence = root / "evidence"
    for file in ("native.json", "warm.log", "inventory.json"):
        if (root / file).exists():
            (root / file).replace(evidence / file)
    require((evidence / "inventory.json").is_file(), "missing inventory")
    paths = [root / f for f in ("sbom.json", "grype.json", "grype.sarif")] + list(evidence.iterdir())
    hashes = {}
    for path in paths:
        require(path.stat().st_size, path.name)
        hashes[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    print("SHA256", hashes)
    save(evidence / "metadata.json", dict(arch=arch, checkout_sha=sha, merge_sha=sha if pr else None,
         head_sha=pr.get("head", {}).get("sha", sha), base_sha=pr.get("base", {}).get("sha"), pr=pr.get("number"),
         tree=run("git", "-C", env["GITHUB_WORKSPACE"], "rev-parse", "HEAD^{tree}"),
         repository=env["GITHUB_REPOSITORY"], repository_id=env["GITHUB_REPOSITORY_ID"], job=env["GITHUB_JOB"],
         run_id=env["GITHUB_RUN_ID"], attempt=env["GITHUB_RUN_ATTEMPT"], os=env["RUNNER_OS"],
         timestamp=time.time(), hashes=hashes))


if __name__ == "__main__":
    {"builder": builder, "image": image, "report": report}[sys.argv[1]](os.environ["ARCH"], Path(os.environ["RUNNER_TEMP"]))
