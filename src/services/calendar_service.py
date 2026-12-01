import threading
import time
import caldav
import niquests  # caldav's HTTP client, see _get_client
from datetime import datetime, date, timedelta
import pytz
from typing import List, Dict, Any, Optional
from src.services.config_service import ConfigService

# One CalDAV operation at a time. The scheduler's B/W and color jobs (and the web API) can
# fetch concurrently, and a caldav DAVClient / niquests session is not safe to share across
# threads. The lock is module level so it also covers separate CalendarService instances
# (api.py and the display service each own one); there is a single account. Worst case a
# fetch holds the lock for minutes (several requests with a 30 s timeout each, plus the one
# retry), so a second caller, including /api/calendar/events, may wait behind a running fetch.
_CALDAV_LOCK = threading.Lock()

RETRY_PAUSE_SECONDS = 2

# Exception type names (matched against each link's whole MRO) that mark a connect/handshake/
# connection-reset failure. Builtin ConnectionResetError, ConnectionRefusedError and
# BrokenPipeError match through their ConnectionError base.
_RETRY_TYPE_NAMES = {"ConnectionError", "ProtocolError", "NewConnectionError",
                     "ConnectTimeout", "ConnectTimeoutError"}
# Never retried, even when a retryable type is also in the chain. Matched on each link's OWN
# fully qualified type only, never on its bases: every urllib3 exception subclasses
# urllib3.exceptions.HTTPError, so excluding "HTTPError" by name over the MRO would exclude
# every urllib3-originated failure, including the retryable ProtocolError. Every niquests
# RequestException is an OSError and niquests' SSLError is a ConnectionError, so these are
# excluded explicitly. Qualified names keep niquests' HTTPError (raise_for_status) apart from
# urllib3's.
_NO_RETRY_TYPES = {"caldav.lib.error.AuthorizationError",
                   "niquests.exceptions.ReadTimeout", "urllib3.exceptions.ReadTimeoutError",
                   "niquests.exceptions.SSLError", "urllib3.exceptions.SSLError",
                   "niquests.exceptions.TooManyRedirects", "niquests.exceptions.InvalidURL",
                   "niquests.exceptions.HTTPError",
                   "niquests.exceptions.ChunkedEncodingError",
                   "builtins.FileNotFoundError"}


def _is_connection_error(exc: Optional[BaseException]) -> bool:
    """True if the cause/context chain of exc holds a connect/handshake/reset failure.

    Retried: ConnectionError (incl. builtin ConnectionResetError/ConnectionRefusedError/
    BrokenPipeError), ProtocolError, NewConnectionError, ConnectTimeout(Error), matched by
    type name over the MRO so niquests/urllib3 need not be imported. Not retried: ReadTimeout
    and plain TimeoutError/socket.timeout (no connect-phase error in the chain), SSLError,
    TooManyRedirects, InvalidURL, HTTPError, ChunkedEncodingError, FileNotFoundError,
    authorization errors and anything else. A not-retried type anywhere in the chain wins;
    those are matched on the link's own type only (see _NO_RETRY_TYPES).
    """
    seen = set()
    found = False
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        cls = type(exc)
        if f"{cls.__module__}.{cls.__qualname__}" in _NO_RETRY_TYPES:
            return False
        if {c.__name__ for c in cls.__mro__} & _RETRY_TYPE_NAMES:
            found = True
        # Deliberately follows __context__ even when __suppress_context__ is set (raise ...
        # from None): a hidden connect failure is still a connect failure for classification.
        exc = exc.__cause__ or exc.__context__
    return found


def _chain_type_names(exc: Optional[BaseException]) -> str:
    names = []
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        names.append(type(exc).__name__)
        exc = exc.__cause__ or exc.__context__
    return " <- ".join(names)


class CalendarError(Exception):
    """The calendar could not be read (message never contains URLs or account names)"""


class CalendarNotConfigured(CalendarError):
    """No calendar credentials are configured"""


class CalendarService:
    def __init__(self):
        self.config_service = ConfigService()
        self.client = None
        self.calendar = None
    
    def _get_client(self, apple_id: str = None, app_password: str = None):
        """Get CalDAV client with authentication"""
        if not apple_id:
            apple_id = self.config_service.get('apple_id')
        if not app_password:
            app_password = self.config_service.get('app_password')
            
        if not apple_id or not app_password:
            raise ValueError("Apple ID and App Password are required")
        
        # iCloud CalDAV URL
        url = f"https://caldav.icloud.com/"
        
        try:
            client = caldav.DAVClient(
                url=url,
                username=apple_id,
                password=app_password,
                timeout=30
            )
            # caldav's default niquests session upgrades iCloud to HTTP/3 (QUIC) once the
            # server advertises Alt-Svc h3. On the Pi's Wi-Fi the QUIC datagrams fail with
            # OSError errno 90 (EMSGSIZE), surfacing as ConnectionError <- ProtocolError on
            # roughly every other request, so the B/W panel kept showing "Kalender nicht
            # erreichbar". Plain HTTP/2 over TCP worked on every attempt (2026-12-02).
            client.session.close()
            client.session = niquests.Session(disable_http3=True)
            return client
        except Exception as e:
            raise Exception(f"Failed to connect to iCloud calendar: {str(e)}")
    
    def test_connection(self, apple_id: str, app_password: str) -> Dict[str, Any]:
        """Test calendar connection"""
        try:
            client = self._get_client(apple_id, app_password)
            principal = client.principal()
            calendars = principal.calendars()
            
            if calendars:
                return {
                    'success': True,
                    'message': f'Successfully connected! Found {len(calendars)} calendar(s).'
                }
            else:
                return {
                    'success': False,
                    'message': 'Connected but no calendars found.'
                }
                
        except Exception as e:
            return {
                'success': False,
                'message': f'Connection failed: {str(e)}'
            }
    
    def _get_calendars(self) -> list:
        """Get all calendars"""
        if not self.client:
            self.client = self._get_client()
        
        principal = self.client.principal()
        calendars = principal.calendars()
        
        if not calendars:
            raise Exception("No calendars found")
        
        return calendars
    
    def _reset_client(self):
        """Drop the DAVClient so the next use reconnects. Call only while holding _CALDAV_LOCK."""
        old, self.client = self.client, None
        if old is not None:
            try:
                old.close()
            except Exception:
                pass

    def _run_serialized(self, operation):
        """Run a CalDAV operation under the lock, retrying once with a fresh client.

        Only connect/handshake/connection-reset failures are retried (see
        _is_connection_error); the first fetch in a fresh process intermittently fails that
        way and succeeds right after. The client is reset on every failed attempt, inside
        the lock, so no other thread can see it half-dropped.
        Only exception type names are logged, never messages or URLs.
        """
        with _CALDAV_LOCK:
            try:
                return operation()
            except Exception as e:
                self._reset_client()
                if not _is_connection_error(e):
                    raise
                print(f"Calendar connection failed ({_chain_type_names(e)}), retrying once")
                time.sleep(RETRY_PAUSE_SECONDS)
            try:
                return operation()
            except Exception:
                self._reset_client()
                raise

    def get_upcoming_events(self, days_ahead: int = 7) -> List[Dict[str, Any]]:
        """Get upcoming events for the next N days from all calendars.

        Raises CalendarNotConfigured if no credentials are set and CalendarError if the
        calendar cannot be read, so callers can tell a failure from an empty calendar.
        """
        if not self.config_service.get('apple_id') or not self.config_service.get('app_password'):
            raise CalendarNotConfigured("calendar credentials are not configured")

        try:
            return self._run_serialized(lambda: self._fetch_upcoming(days_ahead))
        except Exception as e:
            # Exception messages from the CalDAV client can contain the server URL or the
            # account name, so only the exception type is logged and raised.
            print(f"Error fetching calendar events: {type(e).__name__}")
            raise CalendarError(f"calendar unreachable ({type(e).__name__})") from None

    def _fetch_upcoming(self, days_ahead: int) -> List[Dict[str, Any]]:
        calendars = self._get_calendars()
        
        # Define time range
        now = datetime.now(pytz.UTC)
        start_of_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end_date = now + timedelta(days=days_ahead)
        
        event_list = []
        failed_calendars = 0
        last_search_error = None
        parse_failures: Dict[str, int] = {}  # exception type name -> count, never event content
        returned_events = 0
        
        for calendar in calendars:
            try:
                # Search for events
                events = calendar.search(
                    start=start_of_today,
                    end=end_date,
                    event=True,
                    expand=True
                )
            except Exception as search_error:
                failed_calendars += 1
                last_search_error = search_error
                continue
            
            for event in events:
                returned_events += 1
                try:
                    event_data = self._parse_event_ical(event)
                    if event_data and event_data['start']:
                        event_list.append(event_data)
                except Exception as parse_error:
                    name = type(parse_error).__name__
                    parse_failures[name] = parse_failures.get(name, 0) + 1
        
        if failed_calendars == len(calendars):
            raise CalendarError("every calendar search failed") from last_search_error
        if failed_calendars:
            print(f"✗ {failed_calendars}/{len(calendars)} calendars failed")
        
        if parse_failures:
            summary = ", ".join(f"{name} x{count}" for name, count in sorted(parse_failures.items()))
            print(f"✗ {sum(parse_failures.values())}/{returned_events} events could not be parsed ({summary})")
            if not event_list:
                # the server returned events but none could be read: not an empty calendar
                raise CalendarError("no returned event could be parsed")
        
        # Sort by start time
        event_list.sort(key=lambda x: x['start'])
        
        return event_list

    def _parse_event_ical(self, event) -> Dict[str, Any] | None:
        """Parse a calendar event using the icalendar library (caldav 2.0+)"""
        ical = event.icalendar_instance
        if ical is None:
            return None
        
        for component in ical.walk():
            if component.name != "VEVENT":
                continue
            
            title = str(component.get("SUMMARY", "No Title"))
            
            # Handle start time
            dtstart_prop = component.get("DTSTART")
            start_time = self._parse_ical_dt(dtstart_prop) if dtstart_prop else None
            
            # Handle end time
            dtend_prop = component.get("DTEND")
            end_time = self._parse_ical_dt(dtend_prop) if dtend_prop else None
            
            # Handle location
            location = component.get("LOCATION")
            location = str(location) if location else None
            
            # Handle description
            description = component.get("DESCRIPTION")
            description = str(description) if description else None
            
            # All-day check
            all_day = isinstance(dtstart_prop.dt, date) and not isinstance(dtstart_prop.dt, datetime) if dtstart_prop else False
            
            event_id = str(component.get("UID", "unknown"))
            
            return {
                'id': event_id,
                'title': title,
                'start': start_time,
                'end': end_time,
                'location': location,
                'description': description,
                'all_day': all_day
            }
        
        return None
    
    def _parse_ical_dt(self, prop) -> datetime | None:
        """Parse a datetime/date from an icalendar property"""
        if prop is None:
            return None
        dt = prop.dt if hasattr(prop, 'dt') else prop
        if isinstance(dt, datetime):
            if dt.tzinfo is None:
                dt = pytz.UTC.localize(dt)
            return dt
        elif isinstance(dt, date):
            # Convert date to datetime at midnight UTC
            return datetime(dt.year, dt.month, dt.day, tzinfo=pytz.UTC)
        return None
    
    def get_today_events(self) -> List[Dict[str, Any]]:
        """Get today's events for AI image generation prompt"""
        try:
            return self._run_serialized(self._fetch_today)
        except Exception as e:
            print(f"Error fetching today's events: {type(e).__name__}")
            return []

    def _fetch_today(self) -> List[Dict[str, Any]]:
        calendars = self._get_calendars()
        
        # Get today's events
        now = datetime.now(pytz.UTC)
        start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end_of_day = start_of_day + timedelta(days=1)
        
        event_list = []
        failed_calendars = 0
        last_search_error = None
        
        for calendar in calendars:
            try:
                events = calendar.search(
                    start=start_of_day,
                    end=end_of_day,
                    event=True,
                    expand=True
                )
            except Exception as search_error:
                failed_calendars += 1
                last_search_error = search_error
                continue
            
            for event in events:
                try:
                    event_data = self._parse_event_ical(event)
                    if event_data:
                        event_list.append(event_data)
                except Exception:
                    continue
        
        if failed_calendars == len(calendars) and last_search_error is not None \
                and _is_connection_error(last_search_error):
            # let the retry see a total connection failure; other failures keep returning []
            raise last_search_error

        # Sort by start time
        event_list.sort(key=lambda x: x['start'] if x['start'] else datetime.min.replace(tzinfo=pytz.UTC))
        
        return event_list

