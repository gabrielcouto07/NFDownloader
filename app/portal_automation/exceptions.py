"""Domain errors for the controlled portal automation POC."""


class PortalAutomationError(RuntimeError):
    """Base error for portal automation failures."""


class PortalConfigurationError(PortalAutomationError):
    """Raised when the POC configuration is unsafe or incomplete."""


class PortalProfileError(PortalAutomationError):
    """Raised when the dedicated browser profile cannot be used safely."""


class PortalProfileInUseError(PortalProfileError):
    """Raised when another process already owns the browser profile."""


class PortalBrowserLaunchError(PortalAutomationError):
    """Raised when Playwright cannot start the configured browser."""


class PortalNavigationError(PortalAutomationError):
    """Raised when the configured portal entry page cannot be opened."""


class PortalSessionError(PortalAutomationError):
    """Raised when manual authentication cannot be confirmed safely."""
