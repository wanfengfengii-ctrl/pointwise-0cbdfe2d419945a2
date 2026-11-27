"""Verify the personal ear-return contracts, then run the full original regression.

Failures in either stage exit non-zero so the runtime manifest reports them.
"""
import sys
import unittest


def main():
    ear_suite = unittest.defaultTestLoader.loadTestsFromName('tests.test_ear_return')
    ear_result = unittest.TextTestRunner(verbosity=2).run(ear_suite)
    if not ear_result.wasSuccessful():
        print('EAR RETURN VERIFY FAIL', file=sys.stderr)
        return 1

    full_suite = unittest.defaultTestLoader.discover('tests', top_level_dir='.')
    full_result = unittest.TextTestRunner(verbosity=1).run(full_suite)
    for status, failed_cases in (
        ('FAIL', (test for test, _ in full_result.failures)),
        ('ERROR', (test for test, _ in full_result.errors)),
        ('UNEXPECTED_SUCCESS', full_result.unexpectedSuccesses),
    ):
        for test in failed_cases:
            print(f'{status} {test.id()}')
    successful = full_result.testsRun > 0 and full_result.wasSuccessful()
    print(f'TEST SUMMARY total={full_result.testsRun} failures={len(full_result.failures)} '
          f'errors={len(full_result.errors)} skipped={len(full_result.skipped)} '
          f'expected_failures={len(full_result.expectedFailures)} '
          f'unexpected_successes={len(full_result.unexpectedSuccesses)} '
          f'result={"PASS" if successful else "FAIL"}')
    return 0 if successful else 1


if __name__ == '__main__':
    raise SystemExit(main())
