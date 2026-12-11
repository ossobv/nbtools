import json


class NbtoolsError(Exception):
    pass


class StartupError(NbtoolsError):
    description = 'startup error'


class PorcelainNotImplemented(StartupError):
    def __init__(self):
        super().__init__(
            '--porcelain is not implemented for this lint command')


class StateError(NbtoolsError):
    """
    Base for errors about the state we found in NetBox.

    Subclasses set 'description' (what is wrong) and optionally 'hint'
    (what the user might do about it). The CLI reports both. Do not use
    __doc__ for this: python -OO strips docstrings, and a class without
    its own docstring gets None instead of the parent one.
    """
    description = 'Unexpected state'
    hint = None


class ApiError(StateError):
    """
    NetBox did not answer, or answered with a failure.

    Not a state error in spirit -- nothing is wrong with the data --
    but it travels the same path so that both tools report it in one
    line instead of a traceback. See netbox.translated_errors().
    """
    description = 'NetBox did not answer'
    hint = 'Transient: check the NetBox and proxy logs, then retry.'

    @classmethod
    def from_request_error(cls, error):
        """
        Build one from a pynetbox RequestError

        Says which request failed and how, and leaves out the response
        body that pynetbox pastes into its own message: a 408 from the
        proxy carries an HTML error page, not something to print.

        A 400 is the exception. NetBox answers one with the fields it
        refused and why, as JSON, and that is the only place the reason
        is to be found; see ApiRefused.
        """
        response = getattr(error, 'req', None)
        if response is None:
            return cls(str(error))

        method = getattr(response.request, 'method', '?')
        what = (
            f'{method} {response.url}: '
            f'{response.status_code} {response.reason}')

        if response.status_code == 400:
            try:
                reason = response.json()
            except ValueError:
                pass
            else:
                return ApiRefused(f'{what}: {json.dumps(reason)}')

        return cls(what)


class ApiRefused(ApiError):
    """
    NetBox answered, and refused the request as invalid

    The message ends in NetBox's own reasons, e.g.
    {"custom_fields": ["This field is required."]}, or a list of
    those for a bulk request, one per record.
    """
    description = 'NetBox refused the request'
    hint = 'Not transient: retrying will not help, the reason above will.'


class InvalidInput(StateError):
    """
    An input line did not hold the values it should.

    Not a state error either -- see ApiError -- but it travels the
    same path, so that a bad line arriving on stdin is one line of
    complaint instead of a traceback out of the middle of a stream.
    It is the rejection argparse does for the values that come in as
    arguments, in the place where there is no argparse to do it.
    """
    description = 'Input could not be read'
    hint = 'One item per line, its values separated by whitespace.'


class NotFound(StateError):
    description = 'Something does not seem to exist'
    hint = 'Check your arguments.'


class ItemExistsElsewhere(StateError):
    description = 'Something exists elsewhere already'
    hint = 'Check arguments, or force-delete/replace.'


class UnrecognisedItem(StateError):
    description = 'Something does not seem to exist'
    hint = 'Check your (target) arguments.'


class UnrecognisedItemOnSource(StateError):
    description = 'Something expected in the source does not exist'
    hint = 'Check your arguments.'


class UnrecognisedItemOnTarget(StateError):
    description = (
        'Something exists on target that does not exist in the source')
    hint = 'You should maybe remove it.'


class TargetCountMismatch(StateError):
    description = 'There is not one target for every source'
    hint = 'Pass one --target for each switch port the gateways sit on.'


class TargetIsSubinterface(StateError):
    description = 'A target names a subinterface, not a port'
    hint = (
        'The subinterface suffix is copied from the source interface, '
        'so naming a subinterface would nest a second suffix under it.')


class PeerIsNotAPort(StateError):
    description = 'A cable does not end on a switch port'
    hint = (
        'Nothing was changed. Fix the cable or the interface at its '
        'far end, then run this again.')
