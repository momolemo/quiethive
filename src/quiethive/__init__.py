from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("quiethive")      # celle de pyproject.toml
except PackageNotFoundError:                # sources lancées sans installation
    __version__ = "dev"
