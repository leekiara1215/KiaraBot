"""Verify recorded native child identity before signalling a PID/process group."""
import os
import services


def matches(pid, record, binary, marker, *, allow_legacy=False):
    if not services.process_alive(pid):
        return False
    started = record.get('pid_start_unix')
    observed = services.process_start_unix(pid)
    if started is None:
        if not allow_legacy:
            return False
    elif observed is None or abs(float(started) - observed) > .001:
        return False
    arguments = services.process_arguments(pid)
    if arguments:
        return marker in arguments
    executable = services.process_executable(pid)
    return bool(started is not None and executable and
                os.path.realpath(executable) == os.path.realpath(binary))
