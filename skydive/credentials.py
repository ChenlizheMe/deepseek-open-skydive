"""Per-user OS credentials. No raw key in preferences or project files."""

import sys

from .preferences import KEY_PATTERN

SERVICE = "DeepSeek Open Skydive"
ACCOUNT = "deepseek-api"


class VaultError(Exception):
    pass


def backend():
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring

        vault = WinVaultKeyring()
        vault.persist = "local machine"
        return vault
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring

        return Keyring()
    from keyring.backends.SecretService import Keyring

    return Keyring()


def load():
    try:
        key = backend().get_password(SERVICE, ACCOUNT)
    except Exception:  # noqa: BLE001 - OS backends raise different native errors
        raise VaultError("无法读取系统凭据，请检查本机钥匙串") from None
    return key if key and KEY_PATTERN.fullmatch(key) else ""


def save(key):
    if not KEY_PATTERN.fullmatch(key):
        raise VaultError("DeepSeek API Key 格式错误")
    try:
        backend().set_password(SERVICE, ACCOUNT, key)
    except Exception:  # noqa: BLE001 - OS backends raise different native errors
        raise VaultError("系统凭据不可用，无法保存密钥") from None
