"""Byte-preserving header surgery and bounded-memory mboxrd escaping."""
import base64
import hashlib
import os
import re
from datetime import datetime, timezone
from .safety import ConversionError, signature

CHUNK = 64 * 1024
MAX_HEADERS = 1024 * 1024
ESCAPE = re.compile(br'(?m)^(>*From )')
REPLACED = {b'x-mozilla-status', b'x-mozilla-status2', b'x-mozilla-keys',
            b'status', b'x-status', b'content-length'}


class MessageFormatError(ConversionError):
    """An unusable message detected before writing any mailbox bytes."""


class MboxEscaper:
    """Buffer at most 'From '; arbitrarily many leading > are counted."""
    def __init__(self, output):
        self.output = output
        self.at_start = True
        self.arrows = 0
        self.prefix = b''

    def emit_arrows(self, count):
        while count:
            n = min(count, CHUNK)
            self.output.write(b'>' * n)
            count -= n

    def feed(self, chunk):
        pos = 0
        while pos < len(chunk):
            if self.at_start:
                if not self.prefix and not self.arrows:
                    end = chunk.rfind(b'\n', pos)
                    if end >= pos:
                        self.output.write(ESCAPE.sub(br'>\1', chunk[pos:end+1]))
                        pos = end + 1
                        continue
                if not self.prefix:
                    end = pos
                    while end < len(chunk) and chunk[end] == 62:
                        end += 1
                    self.arrows += end - pos
                    pos = end
                    if pos == len(chunk):
                        return
                while pos < len(chunk) and len(self.prefix) < 5:
                    self.prefix += chunk[pos:pos+1]
                    pos += 1
                    if not b'From '.startswith(self.prefix):
                        break
                if b'From '.startswith(self.prefix) and len(self.prefix) < 5:
                    return
                self.emit_arrows(self.arrows + (self.prefix == b'From '))
                self.output.write(self.prefix)
                self.at_start = self.prefix.endswith(b'\n')
                self.arrows, self.prefix = 0, b''
            else:
                end = chunk.find(b'\n', pos)
                end = len(chunk) if end < 0 else end + 1
                self.output.write(chunk[pos:end])
                self.at_start = chunk[end-1:end] == b'\n'
                pos = end

    def finish(self):
        self.emit_arrows(self.arrows)
        self.output.write(self.prefix)


# Use the same field-name syntax for ordinary headers and fields glued to
# an envelope. Never search the whole line for a colon: clocks contain them.
FIELD_START = re.compile(br'[!-9;-~]+:')
CLOCK = re.compile(br'(?<![0-9])[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?(?:[.,][0-9]+)?')
# Some exporters omit the time. Match dates and clocks in source order
# so a clock in the first header's value cannot swallow that header.
ENVELOPE_STAMP = re.compile(
    br'(?P<date>(?<![0-9])(?:0?[1-9]|[12][0-9]|3[01])[ \t]+'
    br'(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[ \t]+[0-9]{4}[ \t]*)'
    br'|' + CLOCK.pattern, re.IGNORECASE)
# The sender can wrap inside a display name, after the address. In that
# case require a date component (year or day) just before the clock.
# Stop at a colon so an indented field containing a date stays an error.
WRAPPED_SENDER = re.compile(
    br'[ \t](?:[ \t]*<[^<>\r\n]*>|[^:\r\n]*[0-9][ \t]+(?=[0-9]{1,2}:[0-9]{2}))')
# A zone with no delimiter before the next field needs a known endpoint.
# A space-delimited zone can be recognized without knowing its abbreviation.
NAMED_ZONE = (
    br'(?:[A-Za-z]{1,8}(?=[ \t(]|$)|'
    br'UTC|GMT|UT|CEST|CET|EEST|EET|WEST|WET|BST|EST|EDT|CST|CDT|'
    br'MST|MDT|PST|PDT|IDT|IST|JST|AEST|AEDT)')
# RFC dates put the year before the clock. Traditional mbox dates put it
# after, sometimes with a zone on either side. Consume the suffix once so
# a failed match cannot reinterpret part of a timezone as a header name.
DATE_SUFFIX = re.compile(
    br'(?:[ \t]+[0-9]{4})?'
    br'(?:[ \t]*(?:GMT|UTC)?[+-][0-9]{2}:?[0-9]{2}|[ \t]+' + NAMED_ZONE + br')?'
    br'(?:[ \t]*\([^()\r\n]*\))?'
    br'(?:[ \t]+[0-9]{4})?[ \t]*')


def envelope_end(line, *, wrapped=False):
    """Return a joined field's offset or the end of a recognized date."""
    allow_clock = not wrapped or WRAPPED_SENDER.match(line)
    for stamp in ENVELOPE_STAMP.finditer(line):
        if stamp['date']:
            if wrapped and b':' in line[:stamp.start()]:
                return None
            end = stamp.end()
            # In a full timestamp, "07:" starts the time, not a field.
            if CLOCK.match(line, end):
                continue
        elif allow_clock:
            end = DATE_SUFFIX.match(line, stamp.end()).end()
        else:
            continue
        if end == len(line) or FIELD_START.match(line, end):
            return end
    return None


def message_headers(raw):
    if not raw.startswith(b'From '):
        return raw
    first, _, rest = raw.partition(b'\n')
    first = first.removesuffix(b'\r')
    end = envelope_end(first)
    if end is not None:
        return raw[end:] if end < len(first) else rest
    if rest.startswith((b' ', b'\t')):
        second, _, remaining = rest.partition(b'\n')
        second = second.removesuffix(b'\r')
        end = envelope_end(second, wrapped=True)
        if end is not None:
            return rest[end:] if end < len(second) else remaining
    return rest


def _terminated_headers(raw):
    """Terminate an EOF-shortened last line for parsing and output only."""
    if not raw or raw.endswith(b'\n'):
        return raw
    last_lf = raw.rfind(b'\n')
    crlf = last_lf > 0 and raw[last_lf - 1:last_lf] == b'\r'
    return raw + (b'\r\n' if crlf and not raw.endswith(b'\r') else b'\n')


def read_headers(src):
    """Return source header bytes, original separator, and any body bytes read ahead."""
    lines, total = [], 0
    while True:
        line = src.readline(MAX_HEADERS + 1 - total)
        total += len(line)
        if total > MAX_HEADERS:
            raise MessageFormatError('Message headers exceed 1 MiB limit')
        if line in (b'', b'\n', b'\r\n'):
            raw = b''.join(lines)
            have_field = False
            fields = message_headers(_terminated_headers(raw)).split(b'\n')[:-1]
            for index, field_line in enumerate(fields):
                if field_line[:1] in (b' ', b'\t'):
                    if not have_field:
                        raise MessageFormatError('Header continuation without a field')
                elif FIELD_START.match(field_line):
                    have_field = True
                elif not line:
                    # Without a blank line, only a complete header block is safe.
                    raise MessageFormatError('Message lacks a header/body separator')
                elif index == len(fields) - 1:
                    # The blank line belongs after the first line of the body.
                    # Slice the original bytes to preserve any leading envelope.
                    return raw[:-len(lines[-1])], b'', lines[-1] + line
                else:
                    raise MessageFormatError('Malformed message header')
            if not line and not have_field:
                raise MessageFormatError('Message lacks a header/body separator')
            return raw, line, b''
        lines.append(line)


def metadata_headers(headers, flags, newline, keywords):
    headers = message_headers(headers)
    fields = []
    for part in headers.split(b'\n')[:-1]:
        line = part + b'\n'
        if line[:1] in (b' ', b'\t'):
            fields[-1] += line
        else:
            fields.append(line)
    retained = b''.join(f for f in fields if f.split(b':', 1)[0].lower() not in REPLACED)
    bits = sum(bit for flag, bit in [('S', 1), ('R', 2), ('F', 4), ('P', 4096)] if flag in flags)
    generated = [f'X-Mozilla-Status: {bits:04X}'.encode(), b'X-Mozilla-Status2: 00000000']
    if keywords:
        generated.append(b'X-Mozilla-Keys: ' + ' '.join(keywords).encode('ascii'))
    return newline.join(generated) + newline + retained


def write_message(src, output, flags, keywords=()):
    before = signature(os.fstat(src.fileno()))
    raw_headers, separator, body_prefix = read_headers(src)
    source_headers = raw_headers + separator
    digest = hashlib.sha256(source_headers)
    raw_headers = _terminated_headers(raw_headers)
    newline = separator or (b'\r\n' if raw_headers.endswith(b'\r\n') else b'\n')
    headers = metadata_headers(raw_headers, flags, newline, keywords)
    timestamp = datetime.fromtimestamp(before[4] / 1e9, timezone.utc)
    # Fixed English names avoid locale-dependent envelope timestamps.
    weekdays = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')
    months = ('Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec')
    date = f'{weekdays[timestamp.weekday()]} {months[timestamp.month-1]} {timestamp.day:2d} {timestamp:%H:%M:%S %Y}'
    start = output.tell()
    output.write(f'From - {date}\n'.encode('ascii'))
    escaper = MboxEscaper(output)
    escaper.feed(headers + newline)
    digest.update(body_prefix)
    escaper.feed(body_prefix)
    last = b'\n'
    body_size = len(body_prefix)
    while chunk := src.read(CHUNK):
        digest.update(chunk)
        escaper.feed(chunk)
        last = chunk[-1:]
        body_size += len(chunk)
    escaper.finish()
    padding = b'\n' if last == b'\n' else b'\n\n'
    output.write(padding)
    if signature(os.fstat(src.fileno())) != before:
        raise ConversionError('Source message changed while reading')
    return dict(offset=start, length=output.tell()-start, source_sha256=digest.hexdigest(),
                source_size=len(source_headers)+body_size,
                source_headers_base64=base64.b64encode(source_headers).decode(),
                inserted_separator=not separator,
                body_size=body_size, padding_bytes=len(padding), status_flags=flags,
                source_envelope=raw_headers.startswith(b'From '), mtime_ns=before[4])
