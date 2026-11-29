"""Editing existing data/outputs/*.yaml files without losing their comments,
quoting or indentation (which a PyYAML load/dump would)."""
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.util import load_yaml_guess_indent

import add_output


def load(path):
    """(document, yaml) - pass both back to save()."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    _, indent, offset = load_yaml_guess_indent(text)
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 4096
    yaml.indent(mapping=2, sequence=indent or 2, offset=offset or 0)
    return yaml.load(text), yaml


def save(path, document, yaml):
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(document, f)


def insert_ordered(document, key, value):
    """Set a top-level key, placing a new one in the usual field order."""
    if key in document:
        document[key] = value
        return
    order = add_output.FIELD_ORDER
    earlier = set(order[:order.index(key)])
    position = max((i + 1 for i, k in enumerate(document) if k in earlier), default=len(document))
    document.insert(position, key, value)


def block_map(values=()):
    mapping = CommentedMap(values)
    mapping.fa.set_block_style()
    return mapping


def extend_list(document, key, values):
    """Append to a top-level list (creating it if need be)."""
    existing = document.get(key)
    if isinstance(existing, CommentedSeq) and len(existing):
        existing.extend(values)
        return
    sequence = CommentedSeq(list(existing or []) + list(values))
    sequence.fa.set_block_style()
    insert_ordered(document, key, sequence)
