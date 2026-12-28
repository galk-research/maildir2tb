"""Reconstruct original bytes from staged records and check their source hashes."""
import base64
import hashlib
import json
import re
from .safety import ConversionError
from .writer import CHUNK, MAX_HEADERS


UNQUOTE = re.compile(br'(?m)^>(?=>*From )')


def decoded_lines(stream, length):
    """Decode complete lines in blocks; track partial leading quote runs."""
    beginning, quotes, probe = True, 0, b''
    while length:
        block = stream.read(min(CHUNK, length))
        if not block:
            raise ConversionError('Truncated staged message')
        length -= len(block)
        while block:
            if beginning:
                if not quotes and not probe:
                    cut = block.rfind(b'\n') + 1
                    if cut:
                        yield UNQUOTE.sub(b'', block[:cut])
                        block = block[cut:]
                        continue
                if not probe:
                    stripped = block.lstrip(b'>')
                    quotes += len(block)-len(stripped)
                    block = stripped
                    if not block:
                        break
                n = min(5-len(probe), len(block))
                # Never consume the start of the next line into this probe.
                newline = block.find(b'\n', 0, n)
                if newline >= 0:
                    n = newline + 1
                probe += block[:n]; block = block[n:]
                if len(probe)<5 and not probe.endswith(b'\n'):
                    break
                quotes -= int(quotes > 0 and probe == b'From ')
                while quotes:
                    n = min(quotes, CHUNK); yield b'>'*n; quotes -= n
                yield probe
                beginning = probe.endswith(b'\n')
                probe = b''
            else:
                cut = block.find(b'\n') + 1
                if cut:
                    yield block[:cut]; block = block[cut:]; beginning = True
                else:
                    yield block; block = b''
    while quotes:
        n = min(quotes,CHUNK); yield b'>'*n; quotes -= n
    if probe:
        yield probe


def verify_payload(payload, metadata):
    current_path, mailbox = None, None
    try:
        with open(metadata/'manifest.jsonl', encoding='utf-8') as manifest:
            for line in manifest:
                record=json.loads(line)
                if record['type']!='message': continue
                if record['mailbox']!=current_path:
                    if mailbox: mailbox.close()
                    current_path=record['mailbox']
                    mailbox=open(payload/current_path,'rb')
                mailbox.seek(record['offset'])
                envelope=mailbox.readline(256)
                if not envelope.startswith(b'From - ') or not envelope.endswith(b'\n'):
                    raise ConversionError('Invalid staged envelope')
                length=record['length']-len(envelope)
                header=bytearray(); in_header=True
                digest=hashlib.sha256(base64.b64decode(record['source_headers_base64']))
                remaining=record['body_size']; padding=bytearray()
                for part in decoded_lines(mailbox,length):
                    if in_header:
                        header.extend(part)
                        # Both original separator conventions are supported.
                        candidates=[(header.find(s),s) for s in (b'\n\n',b'\r\n\r\n') if s in header]
                        if not candidates:
                            if len(header)>MAX_HEADERS+65536:
                                raise ConversionError('Oversized staged headers')
                            continue
                        index,separator=min(candidates)
                        fields=bytes(header[:index]).split(b'\n')
                        flags=record['status_flags']
                        bits=sum(bit for flag,bit in [('S',1),('R',2),('F',4),('P',4096)] if flag in flags)
                        statuses=[f.rstrip(b'\r') for f in fields if f.lower().startswith(b'x-mozilla-status:')]
                        if statuses!=[f'X-Mozilla-Status: {bits:04X}'.encode()]:
                            raise ConversionError('Staged status mismatch')
                        part=bytes(header[index+len(separator):]); header.clear(); in_header=False
                    count=min(remaining,len(part))
                    digest.update(part[:count]); remaining-=count
                    padding.extend(part[count:])
                    if len(padding)>2:
                        raise ConversionError('Unexpected bytes after staged message body')
                if (in_header or remaining or digest.hexdigest()!=record['source_sha256'] or
                    padding!=b'\n'*record['padding_bytes']):
                    raise ConversionError(f'Message verification failed: {record["source"]!r}')
    finally:
        if mailbox: mailbox.close()
