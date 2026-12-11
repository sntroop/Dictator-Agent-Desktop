"""Build a reusable Docker image layer from a reviewed list of package coordinates."""
import hashlib
import re

APT = re.compile(r"[a-z0-9][a-z0-9+.-]{0,79}(?:=[a-zA-Z0-9.+:~_-]{1,100})?")
PIP = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}(?:==[a-zA-Z0-9_.+!-]{1,100})?")


def packages(values, kind):
    if not isinstance(values, list) or len(values) > 64:
        raise ValueError("Pass a list of up to 64 packages.")
    pattern = APT if kind == "apt" else PIP
    if any(not isinstance(v, str) or not pattern.fullmatch(v) for v in values):
        raise ValueError(f"Invalid {kind} package. Use a package name with an optional exact version.")
    return sorted(set(values))


def merge(old, additions):
    result = {}
    for kind in ("apt", "pip"):
        names = {}
        for coordinate in packages(old.get(kind, []), kind) + packages(additions.get(kind, []), kind):
            name = coordinate.split("=", 1)[0].lower()
            if kind == "pip":
                name = re.sub(r"[._-]+", "-", name)
            names[name] = coordinate
        result[kind] = packages(list(names.values()), kind)
    return result


def image_name(repository, spec):
    if not any(spec.get(k) for k in ("apt", "pip")):
        return repository + ":base"
    lines = [kind + "=" + item for kind in ("apt", "pip") for item in packages(spec.get(kind, []), kind)]
    return repository + ":toolbox-" + hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]


def recipe(stock, spec):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,240}", stock):
        raise ValueError("Invalid base image reference.")
    apt, pip = (packages(spec.get(kind, []), kind) for kind in ("apt", "pip"))
    lines = ["FROM " + stock, "USER root"]
    if apt:
        lines.append("RUN apt-get update && apt-get install -y --no-install-recommends " + " ".join(apt)
                     + " && rm -rf /var/lib/apt/lists/*")
    if pip:
        lines += ["RUN python3 -m venv /opt/dictator-toolbox && /opt/dictator-toolbox/bin/python -m pip install "
                  "--disable-pip-version-check --no-cache-dir " + " ".join(pip),
                  "ENV PATH=/opt/dictator-toolbox/bin:$PATH"]
    return ("\n".join(lines) + "\n").encode()
