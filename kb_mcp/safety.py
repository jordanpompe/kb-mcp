"""Keep secrets and account emails out of the index."""

import re

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\b(?:sk|rk|pk|whsec)_(?:live|test)_[A-Za-z0-9]{16,}"),
    re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}"),
    re.compile(r"\bya29\.[0-9A-Za-z_\-]{20,}"),
    re.compile(r"\b1//0[0-9A-Za-z_\-]{30,}"),
    re.compile(r"\bGOCSPX-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
    re.compile(r"\bre_(?=[A-Za-z0-9_]*\d)[A-Za-z0-9_]{20,}"),
    re.compile(r"\blin_(?:api|oauth)_[A-Za-z0-9]{20,}"),
    re.compile(r"\b(?:npm|hf)_[A-Za-z0-9]{30,}"),
    re.compile(r"\b[A-Za-z0-9]+_sk_[A-Za-z0-9]{20,}"),  # vendor_sk_… keys (21st.dev and similar)
    re.compile(r"\btvly-(?:dev-)?[A-Za-z0-9]{20,}"),
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}"),
    re.compile(r"hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/_\-]{20,}"),
    re.compile(r"discord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_\-]{33}\b"),   # Telegram bot token
    re.compile(r"/webhook(?:-test)?/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"),   # n8n
]
# name=value / "name": "value" where the name says it is a secret
KV_SECRET = re.compile(
    r"""(?ix)
    ( (?:api[_\-]?key|apikey|secret|passw(?:or)?d|passwd|\bpwd|mot\ de\ passe|token(?!s)|private[_\-]?key|access[_\-]?key
       |(?:signing|encryption|session|master|client|auth)[_\-]?key)
      [\w\-]{0,40}["']?\s{0,5}[:=]\s{0,5}["']? )
    (?!\[MASKED|os\.|process\.|getenv|env\b|self\.|None\b|null\b|true\b|false\b|\$|\{|<)
    ([^\s"'\\,;<>`)]{8,})
    """
)
# prose: "the key is …" / "my token was …"; the value needs letters and digits so plain words survive
SAID_SECRET = re.compile(
    r"(?i)(\b(?:api[ _\-]?key|key|secret|passw(?:or)?d|token)\s+(?:is|was)\s*:?\s*[\"'`]?)"
    r"(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])([A-Za-z0-9_\-]{16,})"
)
BEARER = re.compile(r"(?i)(\bbearer\s+|\bauthorization:\s*token\s+)([A-Za-z0-9._~+/\-]{16,}=*)")
URL_CREDS = re.compile(r"(\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:)([^\s@/]{3,})(@)")
BASIC = re.compile(r"(?i)\b(basic\s+)([A-Za-z0-9+/]{12,}={0,2})")
# UPPER_SNAKE_KEY=value, as in .env files and shell exports
ENV_KEY = re.compile(r"""\b([A-Z][A-Z0-9_]*_(?:KEY|API)\s*=\s*["']?)([^\s"'`]{8,})""")


def mask_secrets(text):
    """Replace anything that looks like an API key, token or password with [MASKED]."""
    if not text:
        return text
    for pat in SECRET_PATTERNS:
        text = pat.sub("[MASKED]", text)
    text = KV_SECRET.sub(r"\1[MASKED]", text)
    text = SAID_SECRET.sub(r"\1[MASKED]", text)
    text = BEARER.sub(r"\1[MASKED]", text)
    text = BASIC.sub(r"\1[MASKED]", text)
    text = ENV_KEY.sub(r"\1[MASKED]", text)
    text = URL_CREDS.sub(r"\1[MASKED]\3", text)
    return text


SKIP_EMAIL = re.compile(
    r"""(?ix)
    password\s*reset | reset\s+(?:your\s+)?password | (?:forgot|change)\s+(?:your\s+)?password |
    verification\s+code | verify\s+your\s+(?:email|identity|login|sign) | security\s+code |
    one[\s\-]time\s+(?:code|pass) | \bOTP\b | \b2FA\b | two[\s\-](?:factor|step) | \bMFA\b |
    (?:login|log[\s\-]in|sign[\s\-]in|confirmation|access)\s+(?:code|link) | magic\s+link | your\s+code\s+is |
    r[ée]initiali[sz]ation\s+(?:de\s+(?:votre\s+)?)?mot\s+de\s+passe | mot\s+de\s+passe\s+oubli[ée] |
    code\s+de\s+(?:v[ée]rification|s[ée]curit[ée]|connexion|confirmation) |
    double\s+authentification | authentification\s+[àa]\s+deux | lien\s+de\s+connexion |
    \b\d{6,8}\b.{0,60}\b(?:sign|log)[\s\-]?in\b | \b(?:sign|log)[\s\-]?in\b.{0,60}\b\d{6,8}\b |
    \b(?:your|votre|ton)\s+code\b.{0,20}\b\d{4,8}\b
    """
)
# Any subject about a password is an account email: skip it whatever the wording.
SKIP_SUBJECT = re.compile(r"(?i)\bpass(?:word|code)s?\b|mot\s+de\s+passe|\bmdp\b")


def is_account_email(subject, text=""):
    """Password resets, login codes, 2FA: never index these."""
    return bool(SKIP_SUBJECT.search(subject or "") or SKIP_EMAIL.search(f"{subject} {text}"))
