import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


class WorkflowCryptoError(Exception):
    pass


def _fernet():
    configured_key = getattr(settings, 'WORKFLOW_TRANSACTION_ENCRYPTION_KEY', '')
    if configured_key:
        key = configured_key.encode('ascii')
    else:
        key = base64.urlsafe_b64encode(
            hashlib.sha256(
                b'willchain-workflow-transaction:' + settings.SECRET_KEY.encode('utf-8')
            ).digest()
        )
    try:
        return Fernet(key)
    except (TypeError, ValueError) as error:
        raise WorkflowCryptoError('Workflow transaction encryption key is invalid.') from error


def encrypt_transaction(raw_transaction):
    return _fernet().encrypt(raw_transaction).decode('ascii')


def decrypt_transaction(value):
    try:
        return _fernet().decrypt(value.encode('ascii'))
    except (InvalidToken, UnicodeEncodeError, ValueError) as error:
        raise WorkflowCryptoError('Protected workflow transaction could not be decrypted.') from error
