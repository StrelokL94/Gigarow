"""Recipes: the structural steps applied to a sheet, saved as JSON and replayed on another file."""
from __future__ import annotations

import functools
import json

from formula import FormulaError

RECIPE_OPS = {"add_formula_column", "materialize", "set_sort", "set_filter", "clear_view", "remove_duplicates",
              "add_column", "delete_columns", "rename_column", "move_column", "cast_column", "replace_all", "join",
              "move_columns", "clean_text", "split_column", "merge_columns", "fill_down", "fill_blanks", "map_values",
              "remove_empty_rows", "join_sheet", "first_row_as_headers"}
FORMAT = "gigarow-recipe"


def recorded(fn):
    """Decorator for Document methods: remember the call if it succeeds (outermost call only)."""
    name = fn.__name__

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        depth = getattr(self, "_rec_depth", 0)
        self._rec_depth = depth + 1
        try:
            result = fn(self, *args, **kwargs)
        finally:
            self._rec_depth = depth
        if depth == 0:
            if not hasattr(self, "recipe"):
                self.recipe = []
            self.recipe.append({"op": name, "args": json.loads(json.dumps(list(args), default=str)),
                                "kwargs": json.loads(json.dumps(kwargs, default=str)),
                                "v": getattr(self, "version", 0)})
        return result
    return wrapper


def describe(step) -> str:
    if step.get("label"):                           # a name the user gave the step (Applied steps panel)
        return step["label"]
    op, a, k = step["op"], step.get("args", []), step.get("kwargs", {})
    g = lambda i, key=None, default=None: a[i] if len(a) > i else k.get(key, default)  # noqa: E731
    if op == "add_formula_column":
        return f"Formula column {g(0, 'name')} {g(1, 'text')}"
    if op == "materialize":
        return f"Convert formula column {g(0, 'col')} to values"
    if op == "set_sort":
        spec = g(0, "spec") or []
        return "Sort by " + ", ".join(f"{c} {'↓' if d else '↑'}" for c, d in spec) if spec else "Remove sorting"
    if op == "set_filter":
        return f"Filter {g(0, 'text')}" if g(0, "text") else "Remove filter"
    if op == "clear_view":
        return "Clear sort and filter"
    if op == "remove_duplicates":
        sub = g(0, "subset")
        return "Remove duplicate rows" + (f" (by {', '.join(sub)})" if sub else "")
    if op == "add_column":
        return f"Insert empty column {g(0, 'name')}"
    if op == "delete_columns":
        return "Delete column(s) " + ", ".join(g(0, "cols") or [])
    if op == "rename_column":
        return f"Rename column {g(0, 'old')} → {g(1, 'new')}"
    if op == "move_column":
        return f"Move column {g(0, 'col')} to position {int(g(1, 'new_index') or 0) + 1}"
    if op == "cast_column":
        return f"Change type of {g(0, 'col')} to {g(1, 'kind')}"
    if op == "replace_all":
        return f"Replace “{g(0, 'text')}” with “{g(1, 'repl')}”"
    if op == "join":
        return f"Merge with {g(0, 'other_path')} on {g(1, 'left_key')} = {g(2, 'right_key')} ({g(3, 'how')})"
    if op == "move_columns":
        return f"Move column(s) {', '.join(g(0, 'names') or [])} to position {g(1, 'new_index')}"
    if op == "clean_text":
        return f"Clean ({g(1, 'op')}) {', '.join(g(0, 'cols') or [])}"
    if op == "split_column":
        return f"Split column {g(0, 'col')} at “{g(1, 'sep')}”"
    if op == "merge_columns":
        return f"Merge columns {', '.join(g(0, 'cols') or [])}"
    if op == "fill_down":
        return f"Fill empty cells down in {', '.join(g(0, 'cols') or [])}"
    if op == "fill_blanks":
        return f"Fill empty cells of {', '.join(g(0, 'cols') or [])} with “{g(1, 'value')}”"
    if op == "map_values":
        return f"Fix {len(g(1, 'mapping') or {})} spellings in {g(0, 'col')}"
    if op == "remove_empty_rows":
        return "Remove empty rows"
    if op == "join_sheet":
        return f"Merge with sheet “{g(0, 'sheet')}” on {g(1, 'left_key')} = {g(2, 'right_key')} ({g(3, 'how')})"
    if op == "first_row_as_headers":
        return "Use first row as headers"
    return op


def to_json(steps) -> str:
    return json.dumps({"format": FORMAT, "version": 1,
                       "steps": [dict({"op": s["op"], "args": s["args"], "kwargs": s["kwargs"]},
                                      **({"label": s["label"]} if s.get("label") else {})) for s in steps]},
                      indent=1, ensure_ascii=False)


def from_json(text: str):
    data = json.loads(text)
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise FormulaError("This file is not a recipe.")
    steps = data.get("steps", [])
    for s in steps:
        if s.get("op") not in RECIPE_OPS or not isinstance(s.get("args", []), list) \
                or not isinstance(s.get("kwargs", {}), dict):
            raise FormulaError(f"Unknown step in recipe: {s.get('op')!r}")
    return steps


def apply(doc, steps, progress=None):
    """Replay steps on doc. Stops at the first step that fails and says which one."""
    for i, s in enumerate(steps):
        if progress:
            progress(i, len(steps), describe(s))
        try:
            getattr(doc, s["op"])(*s.get("args", []), **s.get("kwargs", {}))
        except Exception as e:  # noqa: BLE001
            msg = str(e).split("\n\nThis error occurred")[0]
            raise FormulaError(f"Step {i + 1} of {len(steps)} failed – {describe(s)}:\n{msg}") from None
    return len(steps)


def apply_tolerant(doc, steps):
    """Replay steps after a refresh. A step that no longer fits the new data (its column is gone ...) is skipped,
    the other steps still run. Returns the list of (step number, description, reason) that were skipped."""
    skipped = []
    for i, s in enumerate(steps):
        try:
            getattr(doc, s["op"])(*s.get("args", []), **s.get("kwargs", {}))
        except Exception as e:  # noqa: BLE001
            skipped.append((i + 1, describe(s), str(e).split("\n\nThis error occurred")[0].strip()))
    return skipped
