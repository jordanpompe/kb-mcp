import pytest

from kb_mcp.config import load_dotenv
from kb_mcp.safety import is_account_email, mask_secrets


@pytest.mark.parametrize("text,secret", [
    ("KB_JWT_SIGNING_KEY=Zq8v3kL0pQ2wX9yT4uR7sN1mB6cD5eF0gH3jK8lM", "Zq8v3kL0pQ2wX9yT4uR7sN1mB6cD5eF0gH3jK8lM"),
    ("KB_STORAGE_ENCRYPTION_KEY=x3bQ1z9-HkLmN0pQrStUvWxYz0123456789abcdEFg=", "x3bQ1z9-HkLmN0pQrStUvWxYz0123456789"),
    ("SESSION_KEY=abcdef1234567890", "abcdef1234567890"),
    ("Authorization: Basic dXNlcjpwYXNzd29yZDEyMw==", "dXNlcjpwYXNzd29yZDEyMw"),
    ("export OPENAI_API_KEY='sk-proj-abcdefghijklmnopqrstuvwxyz123456'", "abcdefghijklmnopqrstuvwxyz123456"),
    ("signing_key: 9f8e7d6c5b4a3f2e1d0c", "9f8e7d6c5b4a3f2e1d0c"),
    ("post to https://hooks.slack.com/services/T0000/B0000/abcdefghij0123456789", "abcdefghij0123456789"),
    ("https://discord.com/api/webhooks/123456/abcdefghijklmnopqrstuvwxyz", "abcdefghijklmnopqrstuvwxyz"),
    ("bot 123456789:AAabcdefghijklmnopqrstuvwxyz0123456", "AAabcdefghijklmnopqrstuvwxyz0123456"),
    ("n8n: https://n8n.example.com/webhook/0b7c4a2e-1f3d-4e5a-9b8c-7d6e5f4a3b2c", "0b7c4a2e-1f3d-4e5a-9b8c-7d6e5f4a3b2c"),
    ("Authorization: Token abcdef0123456789abcdef", "abcdef0123456789abcdef"),
    ("SMARTLEAD_API=f3c9a1b2-77aa-4c1e-9d0e", "f3c9a1b2-77aa-4c1e-9d0e"),
])
def test_secrets_are_masked(text, secret):
    masked = mask_secrets(text)
    assert "[MASKED]" in masked and secret not in masked


@pytest.mark.parametrize("text", ["sort_key=lambda r: r[0]", "The monkey is on the key ring", "PRIMARY KEY (id)"])
def test_ordinary_text_survives(text):
    assert mask_secrets(text) == text


def test_login_codes_in_the_body_are_account_emails():
    assert is_account_email("Welcome back", "Use 482913 to sign in to Acme. It expires in 10 minutes.")
    assert is_account_email("Acme", "Your code: 5521")
    assert not is_account_email("Roaster repair quote", "Can you come on the 21st at 9am? Invoice 2026-114.")


def test_dotenv_inline_comments_and_quotes(tmp_path):
    env = tmp_path / ".env"
    env.write_text('A=1  # one\nB="x # not a comment"\nC=\'y\'\n# D=4\n')
    assert load_dotenv(env) == {"A": "1", "B": "x # not a comment", "C": "y"}
