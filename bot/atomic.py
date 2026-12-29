"""Writing data files safely (standard library only).

Each file is written whole to a side file and then renamed into place, so a run that is stopped
half way (time limit online, computer asleep, window closed) leaves the previous complete file
instead of a cut-off one. A cut-off prices.json would otherwise be read as "no old prices" and the
price history would be lost on the next run.
"""
import json
import os


def write_text(path, text):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def write_json(path, obj, **kw):
    write_text(path, json.dumps(obj, ensure_ascii=False, **kw))


def write_data(data_dir, name, var, payload):
    """name.json and name.js (window.<var> = ...) with the same payload."""
    text = json.dumps(payload, ensure_ascii=False)
    write_text(os.path.join(data_dir, name + ".json"), text)
    write_text(os.path.join(data_dir, name + ".js"), f"window.{var} = {text};\n")
