"""Record ids as the API receives them: digits only (or empty, which the services read as none).

Services turn these into ints; without the check, a stray value such as "undefined" from a
client reached int() and answered 500 instead of a clear 422.
"""

from typing import Annotated

from pydantic import StringConstraints

IdText = Annotated[str, StringConstraints(pattern=r"^\d{0,18}$")]
