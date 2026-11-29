"""Reader for WoW SavedVariables files (Lua table literals written by the game).

Only the subset WoW writes is supported: assignments `NAME = value` where value is
a table, string, number, boolean or nil. Strings are returned as `bytes` when they
contain non-UTF-8 data (e.g. Auctionator's CBOR blobs), otherwise as `str`.
"""

from __future__ import annotations

_ESCAPES = {
    ord("n"): b"\n", ord("r"): b"\r", ord("t"): b"\t", ord("a"): b"\a", ord("b"): b"\b",
    ord("f"): b"\f", ord("v"): b"\v", ord("\\"): b"\\", ord('"'): b'"', ord("'"): b"'",
    ord("\n"): b"\n",
}


class LuaParseError(ValueError):
    pass


class _Parser:
    def __init__(self, data: bytes):
        self.s = data
        self.i = 0
        self.n = len(data)

    def ws(self) -> None:
        s, n = self.s, self.n
        while self.i < n:
            c = s[self.i]
            if c in b" \t\r\n":
                self.i += 1
            elif s.startswith(b"--", self.i):
                j = s.find(b"\n", self.i)
                self.i = n if j < 0 else j + 1
            else:
                break

    def peek(self) -> int:
        self.ws()
        return self.s[self.i] if self.i < self.n else -1

    def expect(self, ch: bytes) -> None:
        self.ws()
        if not self.s.startswith(ch, self.i):
            raise LuaParseError(f"expected {ch!r} at byte {self.i}")
        self.i += len(ch)

    def string(self):
        q = self.s[self.i]
        self.i += 1
        out = bytearray()
        s = self.s
        while True:
            j = self.i
            # fast path: copy run without quote or backslash
            while j < self.n and s[j] != q and s[j] != 92:
                j += 1
            out += s[self.i:j]
            if j >= self.n:
                raise LuaParseError("unterminated string")
            self.i = j
            if s[j] == q:
                self.i += 1
                break
            # backslash escape
            c = s[j + 1]
            if c in _ESCAPES:
                out += _ESCAPES[c]
                self.i = j + 2
            elif 48 <= c <= 57:
                k = j + 1
                while k < j + 4 and k < self.n and 48 <= s[k] <= 57:
                    k += 1
                out.append(int(s[j + 1:k]) & 0xFF)
                self.i = k
            else:
                raise LuaParseError(f"bad escape at byte {j}")
        b = bytes(out)
        try:
            return b.decode("utf-8")
        except UnicodeDecodeError:
            return b

    def number(self):
        j = self.i
        while j < self.n and self.s[j] in b"+-0123456789.eExXabcdefABCDEF":
            j += 1
        tok = self.s[self.i:j].decode()
        self.i = j
        try:
            return int(tok, 0) if tok.lower().startswith(("0x", "-0x")) else int(tok)
        except ValueError:
            return float(tok)

    def value(self):
        c = self.peek()
        if c == ord("{"):
            return self.table()
        if c in (ord('"'), ord("'")):
            return self.string()
        if c == ord("-") or 48 <= c <= 57 or c == ord("."):
            return self.number()
        for word, val in ((b"true", True), (b"false", False), (b"nil", None)):
            if self.s.startswith(word, self.i):
                self.i += len(word)
                return val
        raise LuaParseError(f"unexpected byte {chr(c)!r} at {self.i}")

    def table(self):
        self.expect(b"{")
        out: dict = {}
        idx = 1
        while True:
            c = self.peek()
            if c == ord("}"):
                self.i += 1
                break
            if c == ord("["):
                self.i += 1
                key = self.value()
                self.expect(b"]")
                self.expect(b"=")
                out[key] = self.value()
            else:
                out[idx] = self.value()
                idx += 1
            c = self.peek()
            if c in (ord(","), ord(";")):
                self.i += 1
        return out

    def document(self) -> dict:
        result = {}
        while self.peek() != -1:
            j = self.i
            while j < self.n and (chr(self.s[j]).isalnum() or self.s[j] == ord("_")):
                j += 1
            name = self.s[self.i:j].decode()
            if not name:
                raise LuaParseError(f"expected a variable name at byte {self.i}")
            self.i = j
            self.expect(b"=")
            result[name] = self.value()
        return result


def parse_saved_variables(data: bytes) -> dict:
    return _Parser(data).document()


def as_list(table) -> list:
    """Lua array-like table (keys 1..n) -> Python list."""
    if not isinstance(table, dict):
        return []
    out = []
    i = 1
    while i in table:
        out.append(table[i])
        i += 1
    return out
