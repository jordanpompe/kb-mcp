from datetime import datetime


def local(dt: datetime) -> str:
    return dt.astimezone().strftime("%Y-%m-%d %H:%M")


def trunc(text: str | None, n: int) -> str:
    text = text or ""
    return text if len(text) <= n else text[:n] + f" […{len(text) - n} more chars]"
