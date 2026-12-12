"""Environment-backed secrets access. Persistent plaintext secret files are disabled."""
import os

def save_secret(key: str, value: str):
    """Refuse local persistence; configure secrets through the process environment."""
    raise RuntimeError(
        "Local secret persistence is disabled. Inject credentials through an OS or cloud secret manager."
    )

def load_secret(key: str) -> str:
    """Read one secret from the process environment."""
    return os.environ.get(key, "")

def load_all_secrets() -> dict:
    """Return no persisted values; secrets are intentionally not enumerated."""
    return {}

def list_secret_keys() -> list:
    """List names of configured secret-like environment variables, never their values."""
    markers = ("_API_KEY", "_ACCESS_TOKEN", "_SECRET", "_PRIVATE_KEY")
    return sorted(key for key in os.environ if key.endswith(markers))

if __name__ == "__main__":
    print("SovereignSwarm environment-backed secrets")
    print("Persistent local secret storage: disabled")
    print(f"Configured secret variable names: {list_secret_keys()}")
