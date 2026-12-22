"""Button type enumeration."""

from enum import Enum


class ButtonType(str, Enum):
    """Types of buttons to detect."""

    VORTEX = "vortex"
    WEBSITE = "website"
    WABBAJACK = "wabbajack"
    CLICK = "click"
    UNDERSTOOD = "understood"
    STAGING = "staging"
    # The choice that keeps a plain browser download in the prompt the site
    # shows for files over 500 MB.
    STANDARD_DOWNLOAD = "standard_download"
