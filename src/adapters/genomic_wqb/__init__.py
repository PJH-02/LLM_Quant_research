"""GenomicWQB adapter (W0 gate): pure-module guard, no-submit client, Zone C vault."""

from typing import TYPE_CHECKING, Any

from adapters.genomic_wqb.module_guard import (
    FORBIDDEN_MODULES,
    PURE_ALLOWED_MODULES,
    ForbiddenModuleImportError,
    audit_wqb_no_submit_static,
    default_wqb_root,
    install_import_guard,
    is_forbidden_module_name,
    load_pure_module,
)
from adapters.genomic_wqb.nosubmit_client import (
    SAFE_FACADE_METHODS,
    SUBMIT_URL_PATTERN,
    SafeWqbSessionFacade,
    assert_not_submit_url,
    install_http_submit_guard,
    is_submit_url,
    make_nosubmit_client_class,
)

if TYPE_CHECKING:
    from adapters.genomic_wqb.vault import (
        VaultCorruptedError,
        VaultCredentialMissingError,
        VaultError,
        VaultKeyMissingError,
        WqbCredentials,
        WqbCredentialVault,
    )


def __getattr__(name: str) -> Any:
    # Preserve package exports without importing the vault CLI before python -m runs it.
    if name in __all__ and name.startswith(("Vault", "Wqb")):
        from adapters.genomic_wqb import vault

        return getattr(vault, name)
    raise AttributeError(name)


__all__ = [
    "FORBIDDEN_MODULES",
    "PURE_ALLOWED_MODULES",
    "SAFE_FACADE_METHODS",
    "SUBMIT_URL_PATTERN",
    "ForbiddenModuleImportError",
    "SafeWqbSessionFacade",
    "VaultCorruptedError",
    "VaultCredentialMissingError",
    "VaultError",
    "VaultKeyMissingError",
    "WqbCredentialVault",
    "WqbCredentials",
    "assert_not_submit_url",
    "audit_wqb_no_submit_static",
    "default_wqb_root",
    "install_http_submit_guard",
    "install_import_guard",
    "is_forbidden_module_name",
    "is_submit_url",
    "load_pure_module",
    "make_nosubmit_client_class",
]
