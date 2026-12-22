"""Excel number-format strings for TEXT(): 0.00  #,##0  0%  0.0E+00  "$"#,##0.00;[Red]-0  dd/mm/yyyy  hh:mm AM/PM."""
from __future__ import annotations

import datetime as dt
import math
import re
from decimal import ROUND_HALF_UP, Context, Decimal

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
    """Remove [Red], [$-409], [>=100] colour / locale / condition tags (keep currency symbols such as [$€-407] -> € and
    the elapsed times [h] [mm] [ss])."""
    def cur(m):
        t = m.group(1)
        if t.startswith("$"):
            return t[1:].split("-")[0]
        return m.group(0) if re.fullmatch(r"h+|m+|s+", t, re.I) else ""
    return re.sub(r"\[([^\]]*)\]", cur, sec)


def _is_date_fmt(sec):
    s = re.sub(r'"[^"]*"|\\.|_.|\*.', "", sec)
    if re.search(r"\[(h+|m+|s+)\]", s, re.I):
        return True
    s = re.sub(r"\[[^\]]*\]", "", s)
    if re.search(r"0\.0*E|#\.?0*E|E[+-]", s, re.I) and not re.search(r"[ydhs]", s, re.I):
        return False
    return bool(re.search(r"[ydhsmYDHSM]", s)) and not re.search(r"[0#?]", re.sub(r"(?<=[sS])\.0+", "", s))


def _to_datetime(v):
    if isinstance(v, dt.datetime):
        return v
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day)
    if isinstance(v, (int, float)):
        try:                                        # (to a thousandth of a second: 0.1 of a day is not exact)
            return _EPOCH + dt.timedelta(milliseconds=round(float(v) * 86_400_000))
        except (OverflowError, ValueError):
            return None
    return None


_DATE_TOKENS = re.compile(r'''"[^"]*"|\\.|_.|\*.|\[h+\]|\[m+\]|\[s+\]|AM/PM|A/P|y+|m+|d+|h+|s+|\.0+|.''', re.I | re.S)


def _format_date(v, sec):
    d = _to_datetime(v)
    if d is None:
        return None
    toks = _DATE_TOKENS.findall(_strip_decor(sec))
    low = [t.lower() for t in toks]
    ampm = any(t in ("am/pm", "a/p") for t in low)
    parts = [i for i, t in enumerate(low) if t.strip("[]")[:1] in "ymdhs" and t.strip("[]")]     # the date and time parts
    seconds = int((d - _EPOCH).total_seconds())
    out = []
    for i, (t, tl) in enumerate(zip(toks, low)):
        n = len(tl)
        if tl[0] == '"':
            out.append(t[1:-1])
        elif tl[0] == "\\" and n > 1:
            out.append(t[1:])
        elif tl[0] == "_" and n > 1:
            out.append(" ")
        elif tl[0] == "*" and n > 1:
            continue
        elif tl[0] == "[" and n > 2:                    # [h]:mm  the hours go on after 24
            out.append(str(seconds // {"h": 3600, "m": 60, "s": 1}[tl[1]]).rjust(n - 2, "0"))
        elif tl in ("am/pm", "a/p"):
            out.append(("AM" if d.hour < 12 else "PM") if tl == "am/pm" else ("A" if d.hour < 12 else "P"))
        elif tl[0] == "y":
            out.append(f"{d.year:04d}" if n > 2 else f"{d.year % 100:02d}")
        elif tl[0] == "m":
            k = parts.index(i)
            before = low[parts[k - 1]].strip("[]")[0] if k else ""
            after = low[parts[k + 1]].strip("[]")[0] if k + 1 < len(parts) else ""
            if n <= 2:                                  # m next to hours or seconds are minutes
                val = d.minute if before == "h" or after == "s" else d.month
                out.append(f"{val:0{n}d}")
            else:
                out.append(_MONTHS[d.month - 1][:3 if n == 3 else 1 if n == 5 else None])
        elif tl[0] == "d":
            out.append(f"{d.day:0{n}d}" if n <= 2 else _DAYS[d.weekday()][:3 if n == 3 else None])
        elif tl[0] == "h":
            out.append(f"{(d.hour % 12 or 12) if ampm else d.hour:0{min(n, 2)}d}")
        elif tl[0] == "s":
            out.append(f"{d.second:0{min(n, 2)}d}")
        elif tl[:2] == ".0":
            out.append("." + f"{d.microsecond:06d}"[:n - 1])
        else:
            out.append(t)
    return "".join(out)


_WIDE = Context(prec=400, rounding=ROUND_HALF_UP)


def _dec(x):
    """The number as Excel sees it: 15 digits (267.49999999999994 is 267.5); whole numbers keep all of theirs."""
    return Decimal(x) if isinstance(x, (int, Decimal)) else Decimal(f"{x:.15g}")


def _round_dec(x, places):
    return _dec(x).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP, context=_WIDE)


_LITERAL = r'"[^"]*"|\\.|_.|\*.'


def _literal(t):
    """The fixed text of a format: "kg"  \\x  _) (a space as wide as the bracket)."""
    out, i = "", 0
    while i < len(t):
        ch = t[i]
        if ch == '"':
            j = t.find('"', i + 1)
            j = len(t) if j < 0 else j
            out += t[i + 1:j]; i = j + 1
        elif ch in "\\_*" and i + 1 < len(t):
            out += t[i + 1] if ch == "\\" else " " if ch == "_" else ""
            i += 2
        else:
            out += ch; i += 1
    return out


def _format_fraction(x, sec, m):
    """# ?/?  # ??/??  # ?/8"""
    from fractions import Fraction
    whole, num, den = m.group(1), m.group(3), m.group(4)
    v = Fraction(_dec(abs(x)))
    if den.isdigit() and int(den):
        d = int(den)
        n = int(v * d + Fraction(1, 2))
    else:
        # like Excel: the last continued fraction that fits (3.14159 is 3 1/7 with two digits)
        top, (n, d), (n0, d0), rest = 10 ** len(den) - 1, (int(v), 1), (1, 0), v - int(v)
        while rest:
            rest = 1 / rest
            k = int(rest)
            if k * d + d0 > top:
                break
            (n, d), (n0, d0), rest = (k * n + n0, k * d + d0), (n, d), rest - k
    text = ""
    if whole:
        text = str(n // d) if n // d or not n or "0" in whole else ""
        n %= d
    if n or not whole:
        text += (m.group(2) if whole else "") + f"{str(n).rjust(len(num) if '?' in num else 0)}/{str(d).ljust(len(den))}"
    elif "?" in num:                                    # the fraction is left out, its room stays
        text += " " * (len(m.group(2)) + len(num) + 1 + len(den))
    return ("-" if x < 0 else "") + _literal(sec[:m.start()]) + text + _literal(sec[m.end():])


def _format_digits(x, sec, hidden):
    """(000) 000-0000 and 000-00-0000: the digits are spread over the places from the right."""
    places = [i for i, ch in enumerate(hidden) if ch in "0#?"]
    digits = str(int(_round_dec(abs(x), 0)))
    digits = "" if digits == "0" else digits
    out, rest = [], digits
    shown = {}
    for k, i in enumerate(reversed(places)):
        if k == len(places) - 1:                        # the first place takes all the digits that are left
            shown[i] = rest or ("0" if sec[i] == "0" else " " if sec[i] == "?" else "")
        else:
            shown[i] = rest[-1:] or ("0" if sec[i] == "0" else " " if sec[i] == "?" else "")
            rest = rest[:-1]
    i = last = 0
    for i in places:
        out.append(_literal(sec[last:i]) + shown[i])
        last = i + 1
    return ("-" if x < 0 else "") + "".join(out) + _literal(sec[last:])


def _format_number(x, sec, negative_auto):
    sec = _strip_decor(sec)
    if not negative_auto:
        x = abs(x)
    # the places of the digits, without the fixed text around and between them
    hidden = re.sub(_LITERAL, lambda k: "\x01" * len(k.group(0)), sec)
    m = re.search(r"([0#?]+)?(\s+)?(?<![0#?/])([0#?]+)/([0#?]+|\d+)", hidden)
    if m:
        return _format_fraction(x, sec, m)
    m = re.search(r"[0#?](?:[0#?,.]*[0#?])?,*(?:E[+-]0+)?|\.(?=[0#?])", hidden)
    if not m:
        return _literal(sec)
    pic, pre, post = sec[m.start():m.end()], sec[:m.start()], sec[m.end():]
    if re.search(r"[0#?]", hidden[m.end():]) and "." not in hidden and "%" not in hidden:
        return _format_digits(x, sec, hidden)
    pct = (hidden[:m.start()] + hidden[m.end():]).count("%")            # (a "%" between quotes is only text)
    x = _dec(x) * 100 ** pct
    minus = x < 0 and negative_auto
    x = abs(x)
    sci = re.search(r"E([+-])(0+)", pic)
    if sci:
        body = pic[:sci.start()]
        dec = len(body.split(".")[1]) if "." in body else 0
        ip = re.sub(r"[^0#?]", "", body.split(".")[0])
        k = max(1, len(ip))                             # ##0.0E+0: the exponent goes in steps of three
        exp = 0
        if x:
            exp = x.adjusted() // k * k
            if _round_dec(x.scaleb(-exp), dec) >= 10 ** k:
                exp += k
        mant = x.scaleb(-exp) if x else 0
        ms = f"{_round_dec(mant, dec):.{dec}f}"
        ms = "0" * ((ip.count("0") if x else k) - len(ms.partition(".")[0])) + ms
        es = ("-" if exp < 0 else ("+" if sci.group(1) == "+" else "")) + f"{abs(exp):0{len(sci.group(2))}d}"
        text = ms + "E" + es
    else:
        grouping = bool(re.search(r"[0#?],[0#?]", pic))
        trailing = len(re.search(r",*$", pic).group(0)) if re.search(r"[0#?],+$", pic) else 0
        pic2 = pic.rstrip(",") if trailing else pic
        x = x.scaleb(-3 * trailing)
        ip, _, fp = pic2.partition(".")
        dec = len(re.sub(r"[^0#?]", "", fp))
        mind = len(re.sub(r"[^0]", "", ip))
        r = _round_dec(x, dec)
        minus = minus and r != 0                        # -0.001 as 0.00
        s = f"{r:.{dec}f}"
        whole, _, frac = s.partition(".")
        whole = whole.lstrip("0")
        if len(whole) < mind:
            whole = whole.rjust(mind, "0")
        if grouping and whole:
            whole = re.sub(r"(?<=\d)(?=(\d{3})+$)", ",", whole)
        whole = whole.rjust(len(re.sub(r"[^0?]", "", ip)))              # ?: room for a digit that is not there
        # optional decimals (#) drop trailing zeros
        opt = len(fp) - len(fp.rstrip("#?")) if fp else 0
        if opt and frac:
            keep = dec - opt
            frac = frac[:keep] + frac[keep:].rstrip("0")
            frac += "".join(" " for ch in fp[len(frac):] if ch == "?")
        text = whole + ("." + frac if "." in pic2 else "")
    return ("-" if minus else "") + _literal(pre) + text + _literal(post)


def _general(x):
    """The number format General: at most 11 characters wide."""
    a = abs(x)
    if isinstance(x, int) and a < 10 ** 11:
        return str(a)
    if a >= 1e11 or 0 < a < 1e-4 and len(f"{_dec(a):f}") > 11:
        m, _, e = f"{a:.5e}".partition("e")
        return f"{m.rstrip('0').rstrip('.')}E{e[0]}{int(e[1:]):02d}"
    text = f"{_round_dec(a, max(0, 10 - len(str(int(a))))):f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def format_value(v, fmt: str) -> str | None:
    """Format one value like Excel's TEXT(value, fmt)."""
    if v is None:
        return ""
    if not fmt:
        return ""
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
            return _text_section(secs, v)
    x = v if isinstance(v, int) else float(v)
    if isinstance(x, float) and not math.isfinite(x):
        return None                                     # an error stays an error
    sec, auto = _pick_section(secs, x)
    if _is_date_fmt(sec):
        return _format_date(x, sec) if x >= 0 else None
    m = re.search("(General)|@", re.sub(_LITERAL, lambda k: "\x01" * len(k.group(0)), _strip_decor(sec)), re.I)
    if m:
        if not m.group(1):                              # (what stands around @ is only for texts)
            return ("-" if x < 0 else "") + _general(x)
        bare = _strip_decor(sec)
        return ("-" if x < 0 and auto else "") + _literal(bare[:m.start()]) + _general(x) + _literal(bare[m.end():])
    return _format_number(x, sec, auto)


def _pick_section(secs, x):
    """(the part of "positive;negative;zero" or "[>=1000]…;…" that is used for x, True when it needs a minus sign)"""
    rules = [re.search(r"\[(<=|>=|<>|<|>|=)\s*(-?[\d.]+)\]", s) for s in secs[:2]]
    if any(rules):
        ops = {"<": lambda a, b: a < b, ">": lambda a, b: a > b, "<=": lambda a, b: a <= b, ">=": lambda a, b: a >= b,
               "=": lambda a, b: a == b, "<>": lambda a, b: a != b}
        for s, m in zip(secs, rules):
            if m and ops[m.group(1)](x, float(m.group(2))):
                return s, True
        return next((s for s, m in zip(secs[:3], rules + [None]) if not m), secs[0]), True
    if len(secs) >= 3 and x == 0:
        return secs[2], False
    if x < 0 and len(secs) >= 2:
        return secs[1], False
    return secs[0], True


def _text_section(secs, v):
    sec = secs[3] if len(secs) >= 4 else next((s for s in secs if "@" in re.sub(_LITERAL, "", s)), None)
    if sec is None:
        return v
    return "".join(v if t == "@" else _literal(t) for t in re.findall(_LITERAL + "|.", _strip_decor(sec), re.S))
