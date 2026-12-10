"""Bounded, inert pipeline parsing. Never retain raw commands or YAML documents."""

PARSER = 0
LIMIT = 2 * 1024 * 1024

def candidate(p):
    return (p.suffix.lower() in {".yml", ".yaml", ".groovy", ".sh", ".ps1", ".bat", ".cmd",
                                 ".py", ".tf"} or p.name.startswith("Jenkinsfile")
            or p.name in {"Dockerfile", "pom.xml", "package.json", "build.gradle"})


def extract(path, raw):
    return dict(platform="candidate", facts=[], calls=[], issues=[])
