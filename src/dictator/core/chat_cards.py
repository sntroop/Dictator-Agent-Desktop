"""Declarative, locally interactive cards embedded in assistant messages."""
from uuid import uuid4

from .card_library import press, validate_form

KINDS = ("checklist", "plan", "poll", "counter", "table", "board")


def _text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"Supply nonempty text up to {limit} characters.")
    return value.strip()


def make_card(args):
    kind = args.get("kind")
    if kind not in (*KINDS, "review", "interactive"):
        raise ValueError("Choose one of " + ", ".join(KINDS))
    card = dict(id=uuid4().hex, kind=kind, title=_text(args.get("title"), 120), revision=0)
    if kind == "interactive":
        form = validate_form(args["form"])
        card.update(form=form, values={f["key"]: f["value"] for f in form["fields"]})
    elif kind == "board":
        size, target = args.get("size", 3), args.get("target", 3)
        if type(size) is not int or type(target) is not int or not 3 <= target <= size <= 7:
            raise ValueError("Use a square board of 3 to 7 cells per side and a winning line that fits.")
        card.update(size=size, target=target, cells=[""] * (size * size), turn="X", result="")
    elif kind == "review":
        for name, limit in (("text", 16000), ("to", 300), ("note", 500), ("file_name", 255)):
            val = args.get(name, "")
            if not isinstance(val, str) or len(val) > limit:
                raise ValueError(f"Invalid {name}.")
            card[name] = val
    elif kind == "counter":
        card["value"] = 0
    elif kind == "table":
        rows = args.get("rows")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 301:
            raise ValueError("Supply up to 300 rows plus an optional header.")
        if not all(isinstance(row, list) and 1 <= len(row) <= 8 and len(row) == len(rows[0]) for row in rows):
            raise ValueError("Supply rectangular rows of up to eight columns.")
        if not all(isinstance(cell, str) and len(cell) <= 500 for row in rows for cell in row):
            raise ValueError("Each cell needs text up to 500 characters.")
        card["rows"] = [row[:] for row in rows]
    else:
        items = args.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= 32:
            raise ValueError("Supply 1 to 32 items.")
        card["items"] = [_text(item, 200) for item in items]
        card["selected"] = []
    return card


def apply_card(card, choice):
    if type(choice) is not int:
        raise ValueError("Invalid choice.")
    kind = card["kind"]
    if kind == "interactive":
        return {**card, "values": press(card["form"], card["values"], choice), "revision": card["revision"] + 1}
    if kind == "board":
        size, target = card["size"], card["target"]
        cells = list(card["cells"])
        if choice == -1 and card["result"]:
            return {**card, "cells": [""] * len(cells), "turn": "X", "result": "", "revision": card["revision"] + 1}
        if not 0 <= choice < len(cells) or cells[choice] or card["result"]:
            raise ValueError("Choose an empty square during an active game.")
        mark = cells[choice] = card["turn"]
        row, col = divmod(choice, size)
        won = False
        for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
            length = 1
            for sign in (-1, 1):
                r, c = row + sign * dr, col + sign * dc
                while 0 <= r < size and 0 <= c < size and cells[r * size + c] == mark:
                    length += 1
                    r, c = r + sign * dr, c + sign * dc
            if length >= target:
                won = True
                break
        result = mark if won else ("draw" if all(cells) else "")
        return {**card, "cells": cells, "turn": "O" if mark == "X" else "X", "result": result, "revision": card["revision"] + 1}
    if kind == "counter" and choice in (-1, 1):
        return {**card, "value": card["value"] + choice, "revision": card["revision"] + 1}
    if kind not in ("checklist", "poll", "plan") or not 0 <= choice < len(card["items"]):
        raise ValueError("Invalid choice.")
    selected = set(card["selected"])
    if kind == "poll":
        selected = {choice}
    else:
        selected.symmetric_difference_update({choice})
    return {**card, "selected": sorted(selected), "revision": card["revision"] + 1}
