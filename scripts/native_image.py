"""Collect local BuildKit and image observations on the GitHub runner."""

import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import stat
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


DOCKERFILE = Path(".devcontainer/Dockerfile")


def git_dockerfile(commit):
    entry = run("git", "ls-tree", commit, "--", str(DOCKERFILE))
    mode, kind, blob, path = entry.split()
    require((mode, kind, path) == ("100644", "blob", str(DOCKERFILE)), "Dockerfile mode")
    return blob, subprocess.check_output(["git", "cat-file", "blob", blob])


def docker_identity(source):
    blob, data = source
    return dict(blob=blob, sha256=hashlib.sha256(data).hexdigest())


def build_input(commit):
    source = git_dockerfile(commit)
    require(not DOCKERFILE.is_symlink() and DOCKERFILE.is_file() and not DOCKERFILE.stat().st_mode & 0o111
            and DOCKERFILE.read_bytes() == source[1], "Dockerfile build input")
    return source


def external_stages(dockerfile):
    """Accept literal tagged FROMs. Reject syntax we cannot bind to a material."""
    aliases = set()
    stages = {}
    number = 0
    for line in dockerfile.splitlines():
        if not re.match(r"^\s*FROM\b", line, re.I):
            continue
        match = re.fullmatch(r"\s*FROM\s+([\w./:-]+)(?:\s+AS\s+([\w.-]+))?\s*", line, re.I)
        require(match, "unsupported FROM")
        base, alias = match.groups()
        if base.lower() not in aliases and base.lower() != "scratch":
            require(":" in base.split("/")[-1], "expected tagged base")
            stages[str(number) + ":" + (alias or "")] = base
        if alias:
            require(alias.lower() not in aliases, "duplicate stage")
            aliases.add(alias.lower())
        number += 1
    require(stages, "no external base")
    return stages


def observe(base):
    raw = subprocess.check_output(["docker", "buildx", "imagetools", "inspect", "--raw", base])
    manifests = {}
    for entry in json.loads(raw)["manifests"]:
        platform = entry["platform"]
        cpu = platform["architecture"]
        if platform["os"] == "linux" and cpu in ARCHES:
            require(cpu not in manifests, "ambiguous manifest")
            manifests[cpu] = entry["digest"]
    require(manifests.keys() == ARCHES.keys(), "base platforms")
    return dict(index="sha256:" + hashlib.sha256(raw).hexdigest(), manifests=manifests)


def resolved_bases(arch, stages, observed, materials):
    """Buildx reports the index OR a platform manifest, once per distinct source."""
    require(set(stages.values()) == set(observed), "stage inventory")
    actual = {}
    for material in materials:
        uri = material["uri"]
        if not uri.startswith("pkg:docker/"):
            continue
        require(uri not in actual, "ambiguous material")
        actual[uri] = "sha256:" + material["digest"]["sha256"]
    resolved = {}
    for stage, base in stages.items():
        image, tag = base.rsplit(":", 1)
        uri = f"pkg:docker/{image}@{tag}?platform=linux%2F{arch}"
        record = observed[base]
        index = record["index"]
        children = record["manifests"]
        require(children.keys() == ARCHES.keys() and len({index, *children.values()}) == 3
                and all(re.fullmatch(r"sha256:[0-9a-f]{64}", d) for d in [index, *children.values()]), "invalid index")
        digest = actual.get(uri)
        require(digest in (index, children[arch]), "missing or inconsistent BuildKit material: " + uri)
        resolved[stage] = dict(base=base, uri=uri, digest=digest, kind="index" if digest == index else "manifest",
                               selected_manifest=children[arch])
    require(set(actual) == {r["uri"] for r in resolved.values()}, "unexpected Docker material")
    return resolved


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
    source = build_input(os.environ["EXPECTED_SHA"])
    stages = external_stages(source[1].decode())
    observed = {base: observe(base) for base in sorted(set(stages.values()))}
    save(root / "native.json", dict(dockerfile=docker_identity(source), builder=name, node=nodes[1], inspect=info, server=server,
         runner=runner, machine=machine, arch=arch, stages=stages, observed=observed,
         docker=run("docker", "version"),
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
    cmd = ["docker", "run", "--rm", inspect["Id"]]
    require(run(*cmd, "uname", "-m") == ARCHES[arch][1], "container")
    require(data["dockerfile"] == docker_identity(build_input(os.environ["EXPECTED_SHA"])), "build input changed")
    materials = meta["buildx.build.provenance"]["materials"]
    data.update(materials=materials, resolved=resolved_bases(arch, data["stages"], data["observed"], materials))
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
    data.update(config_digest=meta["containerimage.config.digest"], platform=platform, image=inspect["Id"], size=inspect["Size"], ref=ref,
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


SUITE_DIRS = ("tests", "scripts")
SUITE_FILES = ("conftest.py", "pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini",
               "pyproject.toml", "tox.ini", "setup.cfg")


def test_origin(base, merge, directory="."):
    # A manifest-only candidate always uses the control suite. This is not an eligibility decision.
    paths = run("git", "-C", directory, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only",
                base, merge, "--", *SUITE_DIRS, *SUITE_FILES)
    return "source" if paths else "control"


def test_merge(arch, root):
    env = os.environ
    source = Path(env["SOURCE_ROOT"])
    data = json.loads((root / "native.json").read_text())
    image_id = data["image"]
    require(data["arch"] == arch and image_id == env["TEST_IMAGE"], "test image")
    origin = test_origin(env["CONTROL_SHA"], env["EXPECTED_SHA"], source)
    print("Testinfra suite:", origin, flush=True)
    args = ["-m", "pytest", "-p", "scripts.ci_pytest", "-o", "addopts=", "-v", "tests/docker_image_test.py"]
    if origin == "control":
        subprocess.run([sys.executable, *args], check=True)
    else:
        # Never import the proposed suite on the runner. It sees no socket, credentials or reports.
        # Hide the image's /src. Pre-create nested bind targets only for present inputs
        # because the parent is read-only and even an empty pytest.ini affects discovery.
        suite_root = root / "test-src"
        suite_root.mkdir()
        mounts = ["-v", f"{suite_root}:/src:ro"]
        for name in (*SUITE_DIRS, ".devcontainer", "config"):
            path = source / name
            require(path.is_dir() and not path.is_symlink(), "test input")
            (suite_root / name).mkdir()
            mounts.extend(["-v", f"{path}:/src/{name}:ro"])
        for name in SUITE_FILES:
            path = source / name
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                continue
            require(stat.S_ISREG(mode), "test input")
            (suite_root / name).touch(exist_ok=False)
            mounts.extend(["-v", f"{path}:/src/{name}:ro"])
        container = run("docker", "create", "--network=none", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                        *mounts, "-v", f"{root}/test-deps:/deps:ro", "-w", "/src",
                        "-e", "PYTHONPATH=/deps", "-e", "LOCAL_IMAGE_TEST=1", "-e", "PYTEST_ADDOPTS=",
                        "--entrypoint", "python3.14", image_id, "-B", *args)
        try:
            actual = run("docker", "inspect", "--format", "{{.Image}}", container)
            require(actual == image_id, "source test image")
            # Keep untrusted stdout out of the Actions command parser.
            with (root / "test-output.log").open("wb") as log:
                result = subprocess.run(["docker", "start", "-a", container], stdout=log, stderr=subprocess.STDOUT)
            for line in (root / "test-output.log").read_text(errors="replace").splitlines()[-100:]:
                print("Testinfra |", line.replace("##[", "# #["))
            result.check_returncode()
            require(run("docker", "inspect", "--format", "{{.State.Status}} {{.State.ExitCode}}", container)
                    == "exited 0", "source suite failed")
            (root / "evidence/test-image").write_text(actual)
        finally:
            subprocess.run(["docker", "rm", "-f", container], check=True)
    save(root / "native.json", dict(data, test_origin=origin))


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
    files = ("sbom.json",) if env.get("SBOM_ONLY") else ("sbom.json", "grype.json", "grype.sarif")
    paths = [root / f for f in files] + list(evidence.iterdir())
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
    {"builder": builder, "image": image, "test": test_merge, "report": report}[sys.argv[1]](os.environ["ARCH"], Path(os.environ["RUNNER_TEMP"]))
