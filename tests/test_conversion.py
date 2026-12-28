import base64
import hashlib
import io
import itertools
import json
import os
from pathlib import Path
import subprocess

import pytest
from maildir2tb.converter import convert
from maildir2tb.safety import ConversionError
from maildir2tb.writer import MboxEscaper

HEADER = b'From: sender@example.invalid\nTo: reader@example.invalid\nSubject: fixture\nDate: Tue, 01 Jan 2019 00:00:00 +0000\n'


def maildir(path):
    for name in ('cur', 'new', 'tmp'):
        (path/name).mkdir(parents=True, exist_ok=True)
    return path


def message(root, name='one:2,S', data=None, state='cur'):
    path = root/state/name
    path.write_bytes(data if data is not None else HEADER+b'\nbody\n')
    os.utime(path, ns=(1546300800000000000, 1546300800000000000))
    return path


def snapshot(root):
    return {str(p.relative_to(root)): (p.stat().st_mode, p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in [root, *root.rglob('*')]}


def records(target, root='Maildir'):
    return [json.loads(line) for line in (target/('.maildir2tb-'+root)/'manifest.jsonl').read_text().splitlines()]


def test_roundtrip_independent_git(tmp_path):
    src = maildir(tmp_path/'Maildir')
    bodies = [b'From bare\n>From quoted\n>>From twice\n',
              b'before\n\nFrom other@example.invalid Tue Jan  1 00:00:00 2019\nSubject: fake\n\nafter\n',
              b'\x00\xff\x80binary\n', b'no newline', b'>'*200000+b'From long\n', b'x'*200000+b'\n', b'']
    for i, body in enumerate(bodies):
        newline = b'\r\n' if i % 2 else b'\n'
        header = HEADER.replace(b'\n', newline)
        message(src, f'{i}:2,FRS', header+b'X-Mozilla-Status: 0008'+newline+b'X-Mozilla-Status2: FFFFFFFF'+newline+newline+body)
    before = snapshot(src)
    target = tmp_path/'out'
    summary = convert(src, target)
    split = tmp_path/'split'
    split.mkdir()
    subprocess.run(['git','mailsplit','--mboxrd','--keep-cr',f'-o{split}',str(target/'Maildir')],check=True,capture_output=True)
    extracted = sorted(split.iterdir())
    msgs = [r for r in records(target) if r['type']=='message']
    assert len(extracted)==len(bodies)==summary['messages']
    for file, record in zip(extracted, msgs):
        data = file.read_bytes()
        # git retains the mbox envelope. Discard it, then the rewritten headers.
        data = data.split(b'\n',1)[1]
        boundary = b'\r\n\r\n' if b'\r\n\r\n' in data else b'\n\n'
        headers, body = data.split(boundary,1)
        assert b'X-Mozilla-Status: 0007' in headers
        assert headers.count(b'X-Mozilla-Status:')==1
        assert b'X-Mozilla-Status2: 00000000' in headers
        restored = base64.b64decode(record['source_headers_base64']) + body[:record['body_size']]
        assert hashlib.sha256(restored).hexdigest()==record['source_sha256']
        assert restored==(src/record['source']).read_bytes()
    assert snapshot(src)==before
    assert (target/'.maildir2tb-Maildir'/'COMPLETE').is_file()


def test_all_flags(tmp_path):
    src = maildir(tmp_path/'Maildir')
    for i, bits in enumerate(itertools.product((False,True), repeat=6)):
        flags = ''.join(c for c, enabled in zip('DFPRST', bits) if enabled)
        message(src, f'{i:02}:2,{flags}')
    target = tmp_path/'out'
    convert(src,target)
    data = (target/'Maildir').read_bytes()
    for flags in (r['status_flags'] for r in records(target) if r['type']=='message'):
        value = sum(bit for flag,bit in [('S',1),('R',2),('F',4),('P',4096)] if flag in flags)
        assert f'X-Mozilla-Status: {value:04X}'.encode() in data
    assert b'X-Mozilla-Status: 0008' not in data


@pytest.mark.parametrize('chunk_size',[1,2,4,5,7,65536])
def test_escaping_chunk_boundaries(chunk_size):
    import re
    data = b'From \n>From \n>>From \nFro\n>False\n'+b'>'*1000+b'From end'
    out=io.BytesIO(); esc=MboxEscaper(out)
    for start in range(0,len(data),chunk_size):
        esc.feed(data[start:start+chunk_size])
    esc.finish()
    assert out.getvalue()==re.sub(br'(?m)^(>*From )',br'>\1',data)


@pytest.mark.parametrize('layout',['nested','plus','container'])
def test_hierarchy_and_empty(tmp_path,layout):
    src=tmp_path/'Maildir'
    if layout!='container': message(maildir(src))
    child = src/'.Projects.Client' if layout=='plus' else src/'Projects'/'Client'
    message(maildir(child))
    maildir(src/'.Empty' if layout=='plus' else src/'Empty')
    target=tmp_path/'out'
    result=convert(src,target)
    assert (target/'Maildir.sbd'/'Projects.sbd'/'Client').is_file()
    assert (target/'Maildir.sbd'/'Empty').read_bytes()==b''
    assert (target/'Maildir.sbd'/'Projects').read_bytes()==b''
    assert result['folders']==4


def test_metadata_new_unread_tmp_unicode(tmp_path):
    src=maildir(tmp_path/'Maildir')
    message(src,'a:2,DTa',state='new')
    (src/'dovecot-keywords').write_text('0 customtag\n')
    message(src,'temporary',state='tmp')
    maildir(src/'שלום')
    target=tmp_path/'out'; result=convert(src,target)
    assert result['messages']==1 and result['skipped_tmp']==1
    assert b'X-Mozilla-Status: 0000' in (target/'Maildir').read_bytes()
    assert b'X-Mozilla-Keys: customtag' in (target/'Maildir').read_bytes()
    rec=next(r for r in records(target) if r['type']=='message')
    assert rec['state']=='new' and rec['status_flags']=='DTa'


@pytest.mark.parametrize('scenario',['overlap','reverse_overlap','existing','symlink','collision','malformed','incomplete'])
def test_failure_source_untouched(tmp_path,scenario):
    src=maildir(tmp_path/'Maildir'); message(src)
    target=tmp_path/'out'
    if scenario=='overlap': target=src/'out'
    if scenario=='reverse_overlap': target=tmp_path
    if scenario=='existing':
        target.mkdir(); (target/'Maildir').write_bytes(b'original')
    if scenario=='symlink': (src/'cur'/'link').symlink_to(src/'cur'/'one:2,S')
    if scenario=='collision': maildir(src/'Case'); maildir(src/'case')
    if scenario=='malformed': message(src,'bad:info')
    if scenario=='incomplete': (src/'tmp').rmdir()
    before=snapshot(src)
    with pytest.raises((ConversionError,OSError)):
        convert(src,target)
    assert snapshot(src)==before
    if scenario=='existing': assert (target/'Maildir').read_bytes()==b'original'
    assert not list(tmp_path.glob('.maildir2tb-stage-*'))


def test_existing_target_preserved(tmp_path):
    src=maildir(tmp_path/'Maildir'); message(src)
    target=tmp_path/'out'; target.mkdir(); (target/'Unrelated').write_bytes(b'untouched')
    convert(src,target)
    assert (target/'Unrelated').read_bytes()==b'untouched'
    with pytest.raises(ConversionError): convert(src,target)


@pytest.mark.parametrize('failure',['corruption','source_change','interrupt','disk_full'])
def test_injected_failure(tmp_path, failure):
    src=maildir(tmp_path/'Maildir'); message(src)
    target=tmp_path/'out'
    def hook(event,payload):
        if event!='staged': return
        if failure=='corruption': (payload/'Maildir').write_bytes(b'corrupt')
        if failure=='source_change': message(src,'added:2,')
        if failure=='interrupt': raise KeyboardInterrupt()
        if failure=='disk_full': raise OSError(28,'No space left on device')
    with pytest.raises((ConversionError,OSError,KeyboardInterrupt)):
        convert(src,target,_hook=hook)
    assert not target.exists()
    assert not list(tmp_path.glob('.maildir2tb-stage-*'))


def test_no_clobber_race(tmp_path):
    src=maildir(tmp_path/'Maildir'); message(src)
    target=tmp_path/'out'
    def hook(event,payload):
        if event=='before_publish': target.mkdir()
    with pytest.raises(FileExistsError): convert(src,target,_hook=hook)
    assert target.is_dir() and list(target.iterdir())==[]


def test_partial_publish_journal(tmp_path):
    src=maildir(tmp_path/'Maildir'); message(src); maildir(src/'child')
    target=tmp_path/'out'; target.mkdir()
    calls=0
    def hook(event,payload):
        nonlocal calls
        if event=='before_publish':
            calls+=1
            if calls==2: raise KeyboardInterrupt()
    with pytest.raises(ConversionError,match='Publication incomplete'):
        convert(src,target,_hook=hook)
    stage=next(tmp_path.glob('.maildir2tb-stage-*'))
    assert json.loads((stage/'journal.json').read_text())['published']==['Maildir.sbd']
    assert not (target/'Maildir').exists()


def test_cli_failure(tmp_path):
    result=subprocess.run(['python3','-m','maildir2tb',str(tmp_path/'missing'),str(tmp_path/'out')],capture_output=True)
    assert result.returncode!=0 and b'Conversion failed' in result.stderr


def test_actual_write_error(tmp_path, monkeypatch):
    import maildir2tb.converter as module
    src=maildir(tmp_path/'Maildir'); message(src)
    before=snapshot(src)
    original=module.write_message
    class FailingOutput:
        def __init__(self, output): self.output=output
        def tell(self): return self.output.tell()
        def write(self, data):
            self.output.write(data[:3])
            raise OSError(28,'No space left on device')
    def fail(src,out,flags,keywords): return original(src,FailingOutput(out),flags,keywords)
    monkeypatch.setattr(module,'write_message',fail)
    with pytest.raises(OSError): convert(src,tmp_path/'out')
    assert snapshot(src)==before
    assert not (tmp_path/'out').exists()


def test_attachment_and_duplicate_message_ids(tmp_path):
    src=maildir(tmp_path/'Maildir')
    data=HEADER+b'Message-ID: <same@example.invalid>\nMIME-Version: 1.0\nContent-Type: application/octet-stream\nContent-Transfer-Encoding: base64\n\nAP+A\n'
    message(src,'a:2,S',data); message(src,'b:2,',data)
    result=convert(src,tmp_path/'out')
    assert result['messages']==2
    assert (tmp_path/'out'/'Maildir').read_bytes().count(b'AP+A\n')==2


def test_direct_target_symlink_cannot_truncate_source(tmp_path):
    src=maildir(tmp_path/'Maildir'); msg=message(src)
    target=tmp_path/'out'; target.mkdir(); (target/'Maildir').symlink_to(msg)
    before=snapshot(src)
    with pytest.raises(ConversionError): convert(src,target)
    assert snapshot(src)==before


def test_newline_message_filename(tmp_path):
    src=maildir(tmp_path/'Maildir'); message(src,' leading\nline:2,S')
    result=convert(src,tmp_path/'out')
    assert result['messages']==1


@pytest.mark.parametrize('newline', [b'\n', b'\r\n'])
@pytest.mark.parametrize('heading', [b'Gazebo Test Report:', b'Other Report: details',
                                     b'From another report', b'Heading without a colon'])
def test_missing_separator_before_body_heading(tmp_path, newline, heading):
    src = maildir(tmp_path/'Maildir')
    headers = b'Subject: report' + newline
    body = heading + newline * 2 + b'\xffdetails without final newline'
    raw = headers + body
    message(src, data=raw)
    before = snapshot(src)
    out = tmp_path/'out'
    summary = convert(src, out)
    rec = next(r for r in records(out) if r['type'] == 'message')
    assert rec['inserted_separator'] and len(rec['warnings']) == summary['warnings'] == 1
    assert rec['source_size'] == summary['source_bytes'] == len(raw)
    assert rec['source_sha256'] == hashlib.sha256(raw).hexdigest()
    assert base64.b64decode(rec['source_headers_base64']) == headers
    assert rec['body_size'] == len(body)
    data = (out/'Maildir').read_bytes()
    expected = (b'>' if heading.startswith(b'From ') else b'') + body
    assert data.endswith(headers + newline + expected + b'\n\n')
    split = tmp_path/'split'
    split.mkdir()
    subprocess.run(['git', 'mailsplit', '--mboxrd', '--keep-cr', f'-o{split}',
                    str(out/'Maildir')], check=True, capture_output=True)
    extracted, = split.iterdir()
    fields, decoded = extracted.read_bytes().split(newline * 2, 1)
    assert fields.endswith(b'Subject: report')
    assert decoded[:rec['body_size']] == body
    assert snapshot(src) == before


@pytest.mark.parametrize('tail', [b'X-Report: details', b' folded heading:', b'\tmore text'])
def test_valid_last_header_line_stays_in_headers(tmp_path, tail):
    src = maildir(tmp_path/'Maildir')
    raw = HEADER + tail + b'\n\nbody'
    message(src, data=raw)
    out = tmp_path/'out'
    assert convert(src, out)['warnings'] == 0
    assert raw in (out/'Maildir').read_bytes()


@pytest.mark.parametrize('bad', [b'Bad Field:\nSubject: valid\n\nbody', b'Bad Field:\nAnother bad field:\n\nbody',
                                 b'\torphan continuation\n\nbody', b'bad data', b'A' * (1024*1024+1)])
def test_invalid_headers_reported(tmp_path, bad):
    src = maildir(tmp_path/'Maildir')
    message(src, data=bad)
    before = snapshot(src)
    out = tmp_path/'out'
    summary = convert(src, out)
    assert summary['failed_messages'] == 1 and summary['messages'] == 0
    assert (out/'Maildir').read_bytes() == b''
    meta = out/'.maildir2tb-Maildir'
    failed = json.loads((meta/'failures.jsonl').read_text())
    assert failed['source'] == 'cur/one:2,S' and failed['error']
    assert failed in records(out)
    assert (meta/'PARTIAL').exists() and not (meta/'COMPLETE').exists()
    assert snapshot(src) == before


@pytest.mark.parametrize('newline', [b'\n', b'\r\n'])
@pytest.mark.parametrize('joined', [True, False])
@pytest.mark.parametrize('indent', [b' ', b'\t'])
def test_wrapped_envelope(tmp_path, newline, joined, indent):
    src = maildir(tmp_path/'Maildir')
    envelope = (b'From "Example Sender"' + newline + indent +
                b'<sender@example.invalid>23 May 2011 19:03:20 -0400')
    fields = (b'Return-path: <bounce@example.invalid>' + newline +
              b'\tcontinued' + newline + HEADER.replace(b'\n', newline))
    original = envelope + (b'' if joined else newline) + fields + newline
    raw = original + b'From body\n'
    message(src, data=raw)
    before = snapshot(src)
    out = tmp_path/'out'
    result = convert(src, out)
    assert result['messages'] == 1 and result['failed_messages'] == 0
    data = (out/'Maildir').read_bytes()
    assert envelope not in data and data.count(b'Return-path:') == 1
    assert data.endswith(fields + newline + b'>From body\n\n')
    rec = next(r for r in records(out) if r['type'] == 'message')
    assert rec['source_envelope'] and not rec['inserted_separator']
    assert base64.b64decode(rec['source_headers_base64']) == original
    assert rec['source_sha256'] == hashlib.sha256(raw).hexdigest()
    assert snapshot(src) == before


@pytest.mark.parametrize('newline,indent', [(b'\n', b'        '), (b'\r\n', b'\t')])
@pytest.mark.parametrize('joined', [True, False])
def test_envelope_wrapped_inside_sender_name(tmp_path, newline, indent, joined):
    src = maildir(tmp_path/'Maildir')
    envelope = (b'From sender@example.invalid (Example,' + newline + indent +
                b'Alex)Sun, 06 May 2007 07:59:52 +0200')
    fields = newline.join([b'X-Spam-Flag: YES', b'\tcontinued', b'Subject: fixture', b'', b''])
    raw = envelope + (b'' if joined else newline) + fields + b'body'
    message(src, data=raw)
    before = snapshot(src)
    out = tmp_path/'out'
    result = convert(src, out)
    assert result['messages'] == 1 and result['failed_messages'] == 0
    data = (out/'Maildir').read_bytes()
    assert data.endswith(b'X-Mozilla-Status2: 00000000' + newline + fields + b'body\n\n')
    rec = next(r for r in records(out) if r['type'] == 'message')
    assert rec['source_envelope'] and not rec['inserted_separator']
    assert base64.b64decode(rec['source_headers_base64']) + b'body' == raw
    assert rec['source_sha256'] == hashlib.sha256(raw).hexdigest()
    assert snapshot(src) == before


@pytest.mark.parametrize('second', [b' Subject: indented', b' <sender@example.invalid> no date',
                                    b' Subject: Sun, 06 May 2007 07:59:52 +0200',
                                    b' meeting at 07:59:52',
                                    b' <sender@example.invalid>23 May 2011 19:03:20 -0400 stray text'])
def test_uncertain_wrapped_envelope_still_reported(tmp_path, second):
    src = maildir(tmp_path/'Maildir')
    message(src, data=b'From "Example Sender"\n' + second + b'\n' + HEADER + b'\nbody')
    out = tmp_path/'out'
    assert convert(src, out)['failed_messages'] == 1
    failure = json.loads((out/'.maildir2tb-Maildir'/'failures.jsonl').read_text())
    assert failure['error'] == 'Header continuation without a field'


def test_legacy_envelope(tmp_path):
    src=maildir(tmp_path/'Maildir')
    raw=b'From - Sat Apr 05 20:00:00 2014\n'+HEADER+b'\nFrom body\n>From quote\n'
    message(src,data=raw)
    target=tmp_path/'out'; convert(src,target)
    data=(target/'Maildir').read_bytes()
    assert data.count(b'From - ')==1
    rec=next(r for r in records(target) if r['type']=='message')
    assert rec['source_envelope']
    assert base64.b64decode(rec['source_headers_base64']).startswith(b'From - Sat')
    assert rec['source_sha256']==hashlib.sha256(raw).hexdigest()
    assert (src/'cur'/'one:2,S').read_bytes()==raw


def test_colon_rename_and_collision(tmp_path):
    src=maildir(tmp_path/'Maildir'); message(maildir(src/'.Parent.Child: Detail'))
    target=tmp_path/'out'; summary=convert(src,target)
    assert (target/'Maildir.sbd'/'Parent.sbd'/'Child-- Detail').exists()
    assert summary['folder_renames'] and summary['warnings']>=1
    maildir(src/'.Parent.Child-- Detail')
    with pytest.raises(ConversionError,match='collision'):
        convert(src,tmp_path/'conflict')


@pytest.mark.parametrize('newline',[b'\n',b'\r\n'])
@pytest.mark.parametrize('zone',[b'+0200',b'GMT',b'-0800 (PST)'])
@pytest.mark.parametrize('date',[b'Thu, 27 Mar 2014 12:34:56 ', b'Thu,  7 Mar 2014 2:34:56 ', b'7 Mar 2014 12:34:56 '])
def test_joined_envelope_preserves_first_field(tmp_path,newline,zone,date):
    src=maildir(tmp_path/'Maildir')
    envelope=b'From "Example Sender" <sender@example.invalid>'+date+zone
    first=b'Received: from example.invalid'+newline+b'\tby destination.invalid; synthetic'+newline
    raw=envelope+first+HEADER.replace(b'\n',newline)+newline+b'body\n'
    message(src,data=raw)
    out=tmp_path/'out'; convert(src,out)
    converted=(out/'Maildir').read_bytes()
    assert first in converted
    assert envelope not in converted
    rec=next(r for r in records(out) if r['type']=='message')
    assert base64.b64decode(rec['source_headers_base64'])==envelope+first+HEADER.replace(b'\n',newline)+newline
    assert rec['source_sha256']==hashlib.sha256(raw).hexdigest()



def test_cli_warns_about_colon_root(tmp_path):
    source=maildir(tmp_path/'Mail:dir'); message(source)
    out=tmp_path/'out'
    result=subprocess.run(['python3','-m','maildir2tb',str(source),str(out)],capture_output=True,text=True)
    assert result.returncode==0
    assert 'Warning:' in result.stderr and 'Mail--dir' in result.stderr
    assert (out/'Mail--dir').is_file()



@pytest.mark.parametrize('date',[b'Thu, 27 Mar 2014 12:34:56 CEST',
                                 b'Thu,  7 Mar 2014 12:34:56 CEST',
                                 b'Thu, 27 \xd0\xbc\xd0\xb0\xd1\x80 14 12:34:56'])
def test_localized_joined_envelope(tmp_path,date):
    src=maildir(tmp_path/'Maildir')
    first=b'Received: from example.invalid\n\tby destination.invalid\n'
    raw=b'From sender@example.invalid'+date+first+HEADER+b'\nbody\n'
    message(src,data=raw)
    convert(src,tmp_path/'out')
    assert first in (tmp_path/'out'/'Maildir').read_bytes()


@pytest.mark.parametrize('wrapped', [False, True])
@pytest.mark.parametrize('stamp,field', [
    (b'Mon, 24 Nov 2009 ', b'Received'),
    (b'8 Aug  2010', b'Received'),
    (b'14  Aug 2010', b'Received'),
    (b'7 nov 2009', b'Custom-Trace'),
    (b'Sat Apr  5 20:00:00 2014', b'Received'),
    (b'Sat Apr  5 20:00:00 PDT 2014', b'List-Unsubscribe'),
    (b'27 Mar 2014 12:34:56 +02:00 (GMT+02:00)', b'Authentication-Results'),
    (b'27 Mar 2014 12:34:56+0200', b'Received'),
    (b'27 Mar 2014 12:34:56 GMT+02:00', b'Custom-Trace'),
    (b'27 Mar 2014 12:34:56 CEST', b'DKIM-Signature'),
    (b'27 \xd0\xbc\xd0\xb0\xd1\x80 14 2:34:56', b'Vendor.Foo+Bar'),
    (b'27 Mar 2014 12:34:56 ZZZ ', b'ARC-Seal'),
    (b'27 Mar 2014 12:34:56 -0700', b'custom!field'),
])
def test_joined_field_syntax(tmp_path, wrapped, stamp, field):
    src = maildir(tmp_path/'Maildir')
    envelope = b'From "Sender"' + (b'\r\n\t' if wrapped else b' ') + b'<a@example.invalid>' + stamp
    headers = field + b': first value at 12:10:09\r\n\tcontinuation\r\nSubject: fixture\r\n'
    raw = envelope + headers + b'\r\nbody\r\n'
    message(src, data=raw)
    out = tmp_path/'out'
    summary = convert(src, out)
    assert summary['messages'] == 1 and not summary['failed_messages']
    assert (out/'Maildir').read_bytes().endswith(b'X-Mozilla-Status2: 00000000\r\n' +
                                               headers + b'\r\nbody\r\n\n')
    record = next(r for r in records(out) if r['type'] == 'message')
    assert record['source_sha256'] == hashlib.sha256(raw).hexdigest()
    assert base64.b64decode(record['source_headers_base64']) == envelope + headers + b'\r\n'


def test_date_only_wrapped_name_before_received(tmp_path):
    src = maildir(tmp_path/'Maildir')
    first = b'Received: from mx.example.invalid (mx.example.invalid [192.0.2.1])\n\tby example.invalid\n'
    raw = b'From sender@example.invalid (Example,\n Sender)Mon, 24 Nov 2009 ' + first + HEADER + b'\nbody'
    message(src, data=raw)
    out = tmp_path/'out'
    assert convert(src, out)['messages'] == 1
    assert (out/'Maildir').read_bytes().endswith(first + HEADER + b'\nbody\n\n')


@pytest.mark.parametrize('newline', [b'\n', b'\r\n'])
@pytest.mark.parametrize('terminated', [True, False])
def test_header_only_message_at_eof(tmp_path, newline, terminated):
    src = maildir(tmp_path/'Maildir')
    fields = newline.join([b'From: test@example.invalid', b'Subject: only headers',
                           b'\tfolded', b'Last-Field: retained'])
    raw = fields + (newline if terminated else b'')
    message(src, 'a:2,S', raw)
    message(src, 'b:2,', HEADER+b'\nnext body\n')
    before = snapshot(src)
    out = tmp_path/'out'
    summary = convert(src, out)
    assert summary['messages'] == 2 and summary['failed_messages'] == 0
    assert summary['skipped_empty'] == 0 and summary['warnings'] == 1
    rec, following = [r for r in records(out) if r['type'] == 'message']
    assert rec['body_size'] == 0 and rec['inserted_separator']
    assert 'empty body' in rec['warnings'][0]
    assert rec['source_size'] == len(raw)
    assert rec['source_sha256'] == hashlib.sha256(raw).hexdigest()
    assert base64.b64decode(rec['source_headers_base64']) == raw
    box = (out/'Maildir').read_bytes()
    assert box[:rec['length']].endswith(fields + newline * 2 + b'\n')
    assert box[following['offset']:].startswith(b'From - ')
    assert snapshot(src) == before


def test_retry_header_only_message(tmp_path):
    src = maildir(tmp_path/'Maildir')
    message(src, data=b'broken')
    out = tmp_path/'out'
    convert(src, out)
    meta = out/'.maildir2tb-Maildir'
    fixes = maildir(tmp_path/'fixes')
    message(fixes, data=b'Subject: no body')
    result = convert(fixes, out, retry=meta/'failures.jsonl')
    assert result['recovered_messages'] == 1 and result['failed_messages'] == 0
    assert (out/'Maildir').read_bytes().endswith(b'Subject: no body\n\n\n')
    assert (meta/'COMPLETE').exists() and not (meta/'failures.jsonl').exists()


@pytest.mark.parametrize('raw', [b'Subject: test\nunseparated text', b'From - Sat Apr 05 20:00:00 2014\n',
                                 b'\torphan continuation', b'not a field\nSubject: test\n'])
def test_eof_requires_valid_headers(tmp_path, raw):
    src = maildir(tmp_path/'Maildir')
    message(src, data=raw)
    result = convert(src, tmp_path/'out')
    assert result['failed_messages'] == 1 and result['messages'] == 0


def test_zero_byte_files_are_excluded_without_errors(tmp_path):
    src = maildir(tmp_path/'Maildir')
    message(src, 'empty:2,T', b'')
    message(maildir(src/'.Child'), 'placeholder', b'', state='new')
    message(src, 'valid:2,S', HEADER+b'\n')  # Valid headers with an empty body.
    before = snapshot(src)
    out = tmp_path/'out'
    result = subprocess.run(['python3', '-m', 'maildir2tb', src, out],
                            capture_output=True, text=True)
    assert result.returncode == 0 and not result.stderr
    assert '2 empty files skipped' in result.stdout
    meta = out/'.maildir2tb-Maildir'
    summary = json.loads((meta/'summary.json').read_text())
    assert summary['skipped_empty'] == 2 and summary['messages'] == 1
    assert summary['failed_messages'] == summary['warnings'] == summary['ignored_files'] == 0
    assert (meta/'COMPLETE').exists() and not (meta/'failures.jsonl').exists()
    assert (out/'Maildir').read_bytes().count(b'From - ') == 1
    assert (out/'Maildir.sbd'/'Child').read_bytes() == b''
    assert {r['source'] for r in records(out) if r.get('reason') == 'empty'} == {
        'cur/empty:2,T', '.Child/new/placeholder'}
    assert snapshot(src) == before


def test_retry_old_zero_byte_failure(tmp_path):
    src = maildir(tmp_path/'Maildir')
    message(src, 'placeholder', b'')
    report = tmp_path/'failures.jsonl'
    report.write_text(json.dumps(dict(type='failed', source='cur/placeholder', attempt=0,
                                      error='Message lacks a header/body separator')) + '\n')
    out = tmp_path/'out'
    summary = convert(src, out, retry=report)
    assert summary['messages'] == summary['failed_messages'] == summary['warnings'] == 0
    assert summary['skipped_empty'] == 1
    assert not (out/'.maildir2tb-Maildir'/'failures.jsonl').exists()


def test_cli_partial_and_selective_retry(tmp_path):
    src = maildir(tmp_path/'Maildir')
    out = tmp_path/'out'
    message(src, 'a:2,S', HEADER+b'\nfirst\n')
    message(src, 'b\nbad:2,FR', b'\torphan\n\nprivate body\n')
    message(src, 'c:2,S', HEADER+b'\nlast\n')
    nested = maildir(src/'.Projects.Child')
    message(nested, 'other:2,a', b'incomplete', state='new')
    before = snapshot(src)

    def run(root, *options):
        return subprocess.run(['python3', '-m', 'maildir2tb', *options, root, out],
                              text=True, capture_output=True)

    result = run(src)
    assert result.returncode == 3
    assert 'Header continuation without a field' in result.stderr
    assert 'lacks a header/body separator' in result.stderr
    assert 'private body' not in result.stderr and 'orphan' not in result.stderr
    assert 'Converted 2 messages' in result.stdout
    assert snapshot(src) == before
    box = (out/'Maildir').read_bytes()
    assert box.count(b'From - ') == 2 and b'first\n' in box and b'last\n' in box
    assert b'orphan' not in box and b'private body' not in box
    report = out/'.maildir2tb-Maildir'/'failures.jsonl'
    assert str(report) in result.stderr
    failures = [json.loads(line) for line in report.read_text().splitlines()]
    assert [r['source'] for r in failures] == ['cur/b\nbad:2,FR', '.Projects.Child/new/other:2,a']
    assert 'private body' not in report.read_text()
    assert all(r['attempt'] == 0 for r in failures)
    stale = tmp_path/'stale.jsonl'
    stale.write_bytes(report.read_bytes())

    # A repair copy can contain just the listed files and folder metadata.
    fixes = maildir(tmp_path/'fixes'/'RepairCopy')
    message(fixes, 'b\nbad:2,FR', HEADER+b'\nfixed\n')
    nested = maildir(fixes/'.Projects.Child')
    (nested/'dovecot-keywords').write_text('0 tag\n')
    message(nested, 'other:2,a', b'still missing separator', state='new')
    (fixes/'new'/'unrelated').symlink_to(src)
    message(fixes, 'extra:2,S', HEADER+b'\nnew delivery\n')
    fixes_before = snapshot(fixes)
    result = run(fixes, '--retry', report)
    assert result.returncode == 3, result.stderr
    assert snapshot(fixes) == fixes_before
    assert 'Recovered 1 messages' in result.stdout
    first = (out/'Maildir').read_bytes()
    assert first.count(b'From - ') == 3
    assert first.index(b'first\n') < first.index(b'fixed\n') < first.index(b'last\n')
    assert b'X-Mozilla-Status: 0006' in first
    assert json.loads(report.read_text())['source'] == '.Projects.Child/new/other:2,a'
    assert run(src, '--retry', stale).returncode == 1
    assert (out/'Maildir').read_bytes() == first
    root_stat = (out/'Maildir').stat()

    message(nested, 'other:2,a', HEADER+b'\nsecond fix\n', state='new')
    result = run(fixes, '--retry', report)
    assert result.returncode == 0, result.stderr
    final = out/'.maildir2tb-Maildir'
    assert (final/'COMPLETE').exists() and not report.exists() and not (final/'PARTIAL').exists()
    assert {p.name for p in out.iterdir()} == {'Maildir','Maildir.sbd','.maildir2tb-Maildir'}
    assert (out/'Maildir').stat().st_ino == root_stat.st_ino
    data = (out/'Maildir.sbd'/'Projects.sbd'/'Child').read_bytes()
    assert b'second fix' in data and b'X-Mozilla-Keys: tag' in data
    summary = json.loads((final/'summary.json').read_text())
    assert summary['messages'] == 4 and summary['failed_messages'] == 0
    assert summary['attempt'] == 2 and summary['recovered_messages'] == 1
    assert not any(r['type']=='failed' for r in records(out))
    from maildir2tb.verify import verify_payload
    verify_payload(out, final)
    for info in summary['mailboxes']:
        content = (out/info['path']).read_bytes()
        assert info['sha256'] == hashlib.sha256(content).hexdigest()
        assert info['size'] == len(content)
    assert snapshot(src) == before


@pytest.mark.parametrize('case', ['absolute', 'escape', 'tmp', 'symlink', 'duplicate',
                                  'empty', 'bad_json', 'missing', 'report_link', 'overlap'])
def test_unsafe_or_invalid_retry_fails_before_publication(tmp_path, case):
    src = maildir(tmp_path/'Maildir')
    path = message(src)
    report = tmp_path/'failures.jsonl'
    rel = {'absolute':str(path), 'escape':'../cur/x', 'tmp':'tmp/x',
           'missing':'cur/missing'}.get(case, 'cur/one:2,S')
    if case == 'symlink':
        (src/'new'/'link').symlink_to(path)
        rel = 'new/link'
    line = json.dumps(dict(type='failed', source=rel, error='test', attempt=0))+'\n'
    report.write_text({'empty':'', 'bad_json':'{', 'duplicate':line*2}.get(case, line))
    if case == 'report_link':
        link = tmp_path/'link'
        link.symlink_to(report)
        report = link
    before = snapshot(src)
    out = (src if case == 'overlap' else tmp_path)/'out'
    with pytest.raises((ConversionError, OSError)):
        convert(src, out, retry=report)
    assert not out.exists() and snapshot(src) == before
    assert not list(tmp_path.glob('.maildir2tb-stage-*'))


@pytest.mark.parametrize('problem', ['modified', 'symlink', 'index', 'metadata', 'race',
                                     'interrupted', 'corrupt_staging'])
def test_merge_refuses_conflicts_and_rolls_back(tmp_path, problem):
    src = maildir(tmp_path/'Maildir')
    child = maildir(src/'.Child')
    for folder in (src, child):
        message(folder, 'ok:2,S')
        message(folder, 'bad:2,S', b'broken')
    out = tmp_path/'out'
    convert(src, out)
    report = out/'.maildir2tb-Maildir'/'failures.jsonl'
    for folder in (src, child):
        message(folder, 'bad:2,S', HEADER+b'\nrepaired\n')
    box = out/'Maildir.sbd'/'Child'
    if problem == 'modified':
        box.write_bytes(box.read_bytes().replace(b'body', b'edit'))
    elif problem == 'symlink':
        box.unlink()
        box.symlink_to(child/'cur'/'ok:2,S')
    elif problem == 'index':
        box.with_suffix('.msf').write_bytes(b'index')
    elif problem == 'metadata':
        (report.parent/'unrelated').write_bytes(b'user data')
    before = snapshot(out)
    source_before = snapshot(src)
    calls = 0

    def hook(event, payload):
        nonlocal calls
        if event != 'before_publish':
            return
        calls += 1
        if problem == 'interrupted' and calls == 3:
            raise KeyboardInterrupt()
        if problem == 'corrupt_staging' and calls == 2:
            (payload/'Maildir.sbd'/'Child').write_bytes(b'truncated')
        if problem == 'race' and calls == 2:
            box.write_bytes(b'other writer')
            before.update({k:v for k,v in snapshot(out).items() if k == 'Maildir.sbd/Child'})

    with pytest.raises(KeyboardInterrupt if problem == 'interrupted' else (ConversionError, OSError)):
        convert(src, out, retry=report, _hook=hook)
    after = snapshot(out)
    # Exchanging files can change the parent directory timestamps.
    assert set(before) == set(after)
    assert all(v == after[k] for k,v in before.items() if v[-1] is not None)
    assert snapshot(src) == source_before
    assert not list(tmp_path.glob('.maildir2tb-stage-*'))


def test_retry_matches_clean_import(tmp_path):
    src = maildir(tmp_path/'Maildir')
    child = maildir(src/'Parent'/'Child')
    out = tmp_path/'out'
    for folder in (src, child):
        message(folder, 'b:2,F')
        message(folder, 'a:2,S', b'broken')
        message(folder, 'c:2,S', b'broken')
    convert(src, out)
    report = out/'.maildir2tb-Maildir'/'failures.jsonl'
    for folder in (src, child):
        message(folder, 'a:2,S', HEADER+b'\nAAAA\n')
        message(folder, 'c:2,S', HEADER+b'\nCCCC\n')
    subset = tmp_path/'subset.jsonl'
    subset.write_text(report.read_text().splitlines(keepends=True)[0])
    partial = convert(src, out, retry=subset)
    assert partial['failed_messages'] == 3 and partial['recovered_messages'] == 1
    final = convert(src, out, retry=report)
    clean = tmp_path/'clean'
    expected = convert(src, clean)
    assert final['mailboxes'] == expected['mailboxes']
    assert records(out) == records(clean)
    assert final['messages'] == 6 and final['source_bytes'] == expected['source_bytes']
    assert final['warnings'] == expected['warnings']
