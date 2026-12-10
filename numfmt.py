"""Excel number-format strings for TEXT(): 0.00  #,##0  0%  0.0E+00  "$"#,##0.00;[Red]-0  dd/mm/yyyy  hh:mm AM/PM."""
from __future__ import annotations

import datetime as dt
import re
from decimal import ROUND_HALF_UP, Decimal

_EPOCH = dt.datetime(1899, 12, 30)
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]
_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _split_sections(fmt):
    out, cur, q, esc = [], "", False, False
    for ch in fmt:
        if esc:
            cur += ch; esc = False
        elif ch == "\\":
            cur += ch; esc = True
        elif ch == '"':
            cur += ch; q = not q
        elif ch == ";" and not q:
            out.append(cur); cur = ""
        else:
            cur += ch
    out.append(cur)
    return out


def _strip_decor(sec):
    """Remove [Red], [$-409] colour / locale tags (keep currency symbols such as [$€-407] -> €)."""
    def cur(m):
        t = m.group(1)
        if t.startswith("$"):
            return t[1:].split("-")[0]
        return ""
    return re.sub(r"\[([^\]]*)\]", cur, sec)


def _is_date_fmt(sec):
    s = re.sub(r'"[^"]*"|\\.|_.|\*.', "", sec)
    s = re.sub(r"\[[^\]]*\]", "", s)
    if re.search(r"0\.0*E|#\.?0*E|E[+-]", s, re.I) and not re.search(r"[ydhs]", s, re.I):
        return False
    return bool(re.search(r"[ydhsmYDHSM]", s)) and not re.search(r"[0#?]", s)


def _to_datetime(v):
    if isinstance(v, dt.datetime):
        return v
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day)
    if isinstance(v, (int, float)):
        return _EPOCH + dt.timedelta(days=float(v))
    return None


def _format_date(v, sec):
    d = _to_datetime(v)
    if d is None:
        return None
    sec = _strip_decor(sec)
    toks = re.findall(r'"[^"]*"|\\.|_.|\*.|AM/PM|am/pm|A/P|yyyy|yy|mmmmm|mmmm|mmm|mm|m|dddd|ddd|dd|d|hh|h|ss|s|\.0+|.', sec, re.I)
    ampm = any(t.lower() in ("am/pm", "a/p") for t in toks)
    lowers = [t.lower() for t in toks]
    out = []
    for i, t in enumerate(toks):
        tl = lowers[i]
        if t[:1] == '"':
            out.append(t[1:-1])
        elif t[:1] == "\\":
            out.append(t[1:])
        elif t[:1] == "_":
            out.append(" ")
        elif t[:1] == "*":
            continue
        elif tl == "yyyy":
            out.append(f"{d.year:04d}")
        elif tl == "yy":
            out.append(f"{d.year % 100:02d}")
        elif tl in ("m", "mm"):
            prev = next((lowers[j] for j in range(i - 1, -1, -1) if lowers[j] in ("h", "hh")), None)
            nxt = next((lowers[j] for j in range(i + 1, len(toks)) if lowers[j] in ("s", "ss")), None)
            between_h = prev is not None and all(lowers[j] in (":", " ") or lowers[j][:1] in '"\\_' for j in range(i - 1, -1, -1)
                                                 if lowers[j] not in ("h", "hh") and j > max(k for k in range(i) if lowers[k] in ("h", "hh")))
            is_min = (prev is not None and between_h) or (nxt is not None and all(
                lowers[j] in (":", " ") for j in range(i + 1, next(k for k in range(i + 1, len(toks)) if lowers[k] in ("s", "ss")))))
            val = d.minute if is_min else d.month
            out.append(f"{val:02d}" if tl == "mm" else str(val))
        elif tl == "mmm":
            out.append(_MONTHS[d.month - 1][:3])
        elif tl == "mmmm":
            out.append(_MONTHS[d.month - 1])
        elif tl == "mmmmm":
            out.append(_MONTHS[d.month - 1][0])
        elif tl == "dddd":
            out.append(_DAYS[d.weekday()])
        elif tl == "ddd":
            out.append(_DAYS[d.weekday()][:3])
        elif tl == "dd":
            out.append(f"{d.day:02d}")
        elif tl == "d":
            out.append(str(d.day))
        elif tl in ("h", "hh"):
            h = d.hour % 12 or 12 if ampm else d.hour
            out.append(f"{h:02d}" if tl == "hh" else str(h))
        elif tl in ("s", "ss"):
            out.append(f"{d.second:02d}" if tl == "ss" else str(d.second))
        elif tl in ("am/pm", "a/p"):
            out.append(("AM" if d.hour < 12 else "PM") if tl == "am/pm" else ("A" if d.hour < 12 else "P"))
        elif tl.startswith(".0"):
            out.append("." + f"{d.microsecond:06d}"[:len(tl) - 1])
        else:
            out.append(t)
    return "".join(out)


def _round_dec(x, places):
    q = Decimal(1).scaleb(-places)
    return Decimal(repr(float(x))).quantize(q, rounding=ROUND_HALF_UP)


def _group(intpart):
    return f"{int(intpart):,}" if intpart else ""


def _format_number(x, sec, negative_auto):
    sec = _strip_decor(sec)
    # literals around the picture
    m = re.search(r'[0#?](?:[0#?,.]*[0#?])?,*(?:E[+-]0+)?|\.(?=[0#?])', re.sub(r'"[^"]*"|\\.|_.', lambda k: "\x01" * len(k.group(0)), sec))
    def literal(t):
        out, i = "", 0
        while i < len(t):
            ch = t[i]
            if ch == '"':
                j = t.find('"', i + 1)
                j = len(t) if j < 0 else j
                out += t[i + 1:j]; i = j + 1; continue
            if ch == "\\" and i + 1 < len(t):
                out += t[i + 1]; i += 2; continue
            if ch == "_" and i + 1 < len(t):
                out += " "; i += 2; continue
            if ch == "*":
                i += 2; continue
            out += ch; i += 1
        return out
    if not m:
        return literal(sec.replace("%", "%"))
    pic, pre, post = sec[m.start():m.end()], sec[:m.start()], sec[m.end():]
    pct = (pre + post).count("%")
    x = x * (100 ** pct)
    sign = "-" if x < 0 and negative_auto else ""
    x = abs(x)
    sci = re.search(r"E([+-])(0+)", pic)
    if sci:
        body = pic[:sci.start()]
        dec = len(body.split(".")[1]) if "." in body else 0
        exp = 0
        if x:
            import math
            exp = math.floor(math.log10(x))
            mant = x / 10 ** exp
            if _round_dec(mant, dec) >= 10:
                exp += 1
        mant = x / 10 ** exp if x else 0
        ms = f"{_round_dec(mant, dec):.{dec}f}"
        es = ("-" if exp < 0 else ("+" if sci.group(1) == "+" else "")) + f"{abs(exp):0{len(sci.group(2))}d}"
        text = ms + "E" + es
    else:
        grouping = bool(re.search(r"[0#?],[0#?]", pic))
        trailing = len(re.search(r",*$", pic).group(0)) if re.search(r"[0#?],+$", pic) else 0
        pic2 = pic.rstrip(",") if trailing else pic
        x = x / (1000 ** trailing)
        ip, _, fp = pic2.partition(".")
        dec = len(re.sub(r"[^0#?]", "", fp))
        mind = len(re.sub(r"[^0]", "", ip))
        r = _round_dec(x, dec)
        s = f"{r:.{dec}f}"
        whole, _, frac = s.partition(".")
        whole = whole.lstrip("0")
        if len(whole) < mind:
            whole = whole.rjust(mind, "0")
        if grouping and whole:
            whole = f"{int(whole):,}"
        # optional decimals (#) drop trailing zeros
        opt = len(fp) - len(fp.rstrip("#?")) if fp else 0
        if opt and frac:
            keep = dec - opt
            frac = frac[:keep] + frac[keep:].rstrip("0")
        text = whole + ("." + frac if "." in pic2 else "")
        if not whole and not frac:
            text = "0" if mind else ""
    return sign + literal(pre.replace("%", "%")) + text + literal(post)


def format_value(v, fmt: str) -> str | None:
    """Format one value like Excel's TEXT(value, fmt)."""
    if v is None:
        return ""
    if fmt is None or fmt.strip().lower() == "general" or fmt == "":
        if isinstance(v, float):
            return f"{v:.15g}"
        return str(v)
    secs = _split_sections(fmt)
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (dt.date, dt.datetime)):
        return _format_date(v, secs[0]) if _is_date_fmt(secs[0]) else _format_number(
            (_to_datetime(v) - _EPOCH).total_seconds() / 86400, secs[0], True)
    if isinstance(v, str):
        try:
            v = float(v.replace(",", "")) if v.strip() else v
        except ValueError:
            return (_text_section(secs, v))
        if isinstance(v, str):
            return v
    x = float(v)
    if len(secs) >= 3 and x == 0:
        sec, auto = secs[2], False
    elif x < 0 and len(secs) >= 2:
        sec, auto = secs[1], False
    else:
        sec, auto = secs[0], True
    if _is_date_fmt(sec):
        return _format_date(x, sec)
    return _format_number(x, sec, auto)


def _text_section(secs, v):
    if len(secs) >= 4:
        return re.sub(r"@", v, _strip_decor(secs[3])).replace('"', "")
    return v
