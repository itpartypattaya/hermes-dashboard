"""Read a YAML text with the library at hand: Hermes itself has moved from PyYAML to ruamel.yaml.

As a script it prints a file as JSON: the Python that builds the pages may have neither library, the one of Hermes has.
"""
import json
import sys


def read_yaml(text):
    """ImportError = this Python has no such library."""
    try:
        import yaml
    except ImportError:
        from ruamel.yaml import YAML
        return YAML(typ="safe", pure=True).load(text)
    return yaml.safe_load(text)


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8-sig", errors="replace") as f:
        print(json.dumps(read_yaml(f.read()) or {}, default=str))
