"""The marker for tests that need a real server."""

import os
import unittest


def integration(variable):
    """Run the test case only if this variable holds a server address.

    Without it the case is skipped, unless INTEGRATION_TESTS_REQUIRED=1 (as in CI) turns that into a failure.
    """
    def mark(case):
        if os.getenv(variable):
            return case
        if os.getenv("INTEGRATION_TESTS_REQUIRED") == "1":
            def missing(_):
                raise RuntimeError(f"INTEGRATION_TESTS_REQUIRED=1 but {variable} is not set")
            case.setUpClass = classmethod(missing)
            return case
        return unittest.skip(f"Set {variable} to run against a server")(case)
    return mark
