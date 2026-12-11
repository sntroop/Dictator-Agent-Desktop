"""Build owner-scoped Telegram Mini App server files from Dictator's bundled template."""
import json
import math
import re
from importlib.resources import files

NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")


def distinct(pairs):
    data = dict(pairs)
    if len(pairs) != len(data):
        raise ValueError("Duplicate key in tables.json.")
    return data


def column_spec(data):
    if not isinstance(data, dict) or data.keys() - {"type", "required", "min", "max"}:
        raise ValueError("Invalid column definition.")
    kind = data.get("type")
    required = data.get("required", False)
    if kind not in ("integer", "real", "boolean", "text") or type(required) is not bool:
        raise ValueError("Choose text, integer, real or boolean and a boolean required flag.")
    bounds = {k: data[k] for k in ("min", "max") if k in data}
    if kind == "boolean" and bounds:
        raise ValueError("Boolean columns have no bounds.")
    if kind == "text":
        maximum = bounds.setdefault("max", 1000)
        if "min" in bounds or type(maximum) is not int or not 1 <= maximum <= 20000:
            raise ValueError("Text max length must be 1 to 20000.")
    elif kind in ("integer", "real"):
        for n in bounds.values():
            if type(n) not in (int, float) or (type(n) is int and abs(n) > 2**53-1) or (
                    type(n) is float and (kind == "integer" or not math.isfinite(n))):
                raise ValueError("Invalid numeric column bound.")
        if "min" in bounds and "max" in bounds and bounds["min"] > bounds["max"]:
            raise ValueError("Minimum is greater than maximum.")
    return {"type": kind, "required": required, **bounds}


def project_files(raw, owner):
    if not isinstance(raw, str) or len(raw.encode()) > 65536:
        raise ValueError("tables.json must be at most 64 KB.")
    spec = json.loads(raw, object_pairs_hook=distinct)
    if not isinstance(spec, dict) or set(spec) != {"tables"} or not isinstance(spec["tables"], dict):
        raise ValueError("Expected a tables object.")
    tables = spec["tables"]
    if not 1 <= len(tables) <= 20:
        raise ValueError("Provide 1 to 20 tables.")
    blocks = ["import { table, integer, text, real, boolean } from 'sdk/db';"]
    for name, table in sorted(tables.items()):
        if not NAME.fullmatch(name) or name.startswith("sqlite_") or not isinstance(table, dict) or set(table) != {"columns"}:
            raise ValueError("Invalid table name or columns.")
        columns = table["columns"]
        if not isinstance(columns, dict) or not 1 <= len(columns) <= 30:
            raise ValueError("Provide 1 to 30 columns per table.")
        declaration = ["  id: integer('id').primaryKey({ autoIncrement: true })"]
        for col, values in sorted(columns.items()):
            if not NAME.fullmatch(col) or col in ("id", "updated_at"):
                raise ValueError("Invalid column name.")
            rule = columns[col] = column_spec(values)
            kind = rule["type"]
            initial = {"boolean": "false", "text": "''"}.get(kind, "0")
            suffix = f".notNull().default({initial})" if rule["required"] else ""
            declaration.append(f"  {col}: {kind}('{col}'){suffix}")
        declaration.append("  updated_at: integer('updated_at').notNull().default(0)")
        blocks.append(f"export const t_{name} = table('{name}', {{\n" + ",\n".join(declaration) + "\n});")
    guide = files("dictator.tools.plugins").joinpath("bundled/telegram-miniapp.md").read_text(encoding="utf-8")
    assets = {name: body + "\n" for name, body in re.findall(r'^cat > "\$t/([^"]+)" <<\'TGAPP_EOF\'\n(.*?)\nTGAPP_EOF$',
              guide, re.M | re.S) if name.startswith("tgcloud/") or name in ("tgcloud.jsonc", "web/index.html", "web/loader.js")}
    if "tgcloud/lib/guard.js" not in assets:
        raise ValueError("The Mini App template is unavailable.")
    assets["tgcloud/lib/owner.js"] = f"export const OWNER_ID = {int(owner)};\n"
    assets["tgcloud/lib/spec.js"] = "export const SPEC = " + json.dumps(spec, separators=(",", ":"), sort_keys=True) + ";\n"
    assets["tgcloud/schema.js"] = "\n\n".join(blocks) + "\n"
    return {"files": assets, "tables": spec}
