class RuntimeFault(Exception):
    """Base class for every error this package raises on purpose."""


class ConfigError(RuntimeFault):
    """Settings were invalid or unreadable."""


class ToolError(RuntimeFault):
    """A tool refused or failed in a way the model should see."""


class PermissionDenied(RuntimeFault):
    """An action was blocked by mode, rule or hook."""


class RegistryError(RuntimeFault):
    """A name was missing or registered twice."""
