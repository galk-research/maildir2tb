#!/usr/bin/env python3
"""Opt-in integration check using only a disposable Thunderbird profile."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maildir2tb.converter import convert


class Marionette:
    def __init__(self, sock):
        self.sock = sock
        self.counter = 0
        self.receive()
    def receive(self):
        length = b''
        while not length.endswith(b':'):
            part = self.sock.recv(1)
            if not part: raise RuntimeError('Marionette connection closed')
            length += part
        remaining = int(length[:-1]); data = b''
        while remaining:
            part = self.sock.recv(remaining)
            if not part: raise RuntimeError('Marionette connection closed')
            data += part; remaining -= len(part)
        return json.loads(data)
    def call(self, command, args=None):
        self.counter += 1
        data = json.dumps([0,self.counter,command,args or {}]).encode()
        self.sock.sendall(str(len(data)).encode()+b':'+data)
        response = self.receive()
        if response[2]: raise RuntimeError(response[2])
        return response[3]
    def js(self, script, args=None, asynchronous=False):
        return self.call('WebDriver:ExecuteAsyncScript' if asynchronous else 'WebDriver:ExecuteScript',
                         dict(script=script,args=args or [],newSandbox=False,sandbox='system',scriptTimeout=30000))


def main():
    with tempfile.TemporaryDirectory(prefix='maildir-tb-check-') as temp:
        base=Path(temp); source=base/'Import'; profile=base/'profile'; profile.mkdir()
        for folder in (source,source/'.Projects.Client: Details',source/'.Empty',source/'.שלום'):
            for part in ('cur','new','tmp'): (folder/part).mkdir(parents=True)
        for index,flags in enumerate(('','Sa','FRS','P','DT')):
            (source/'cur'/f'{index}:2,{flags}').write_bytes(
                f'From sender@example.invalidThu, 27 Mar 2014 12:34:56 +0200Received: from example.invalid\n\tby destination.invalid\nFrom: sender@example.invalid\nTo: reader@example.invalid\nSubject: fixture {index}\nMessage-ID: <fixture-{index}@example.invalid>\nDate: Tue, 01 Jan 2019 00:00:00 +0000\n\nFrom bare\n>From quoted\n'.encode())
        (source/'dovecot-keywords').write_text('0 $label1\n')
        (source/'.Projects.Client: Details'/'cur'/'attachment:2,S').write_bytes(b'From: a@example.invalid\nSubject: attachment\nMIME-Version: 1.0\nContent-Type: application/octet-stream\nContent-Disposition: attachment; filename=sample.bin\nContent-Transfer-Encoding: base64\n\nAP+A\n')
        phases=[]
        output=profile/'Mail'/'Local Folders'; output.parent.mkdir()
        convert(source,output)
        with socket.socket() as probe:
            probe.bind(('127.0.0.1',0)); port=probe.getsockname()[1]
        prefs={
            'marionette.port':port,'marionette.enabled':True,
            'mail.accountmanager.accounts':'account1','mail.accountmanager.localfoldersserver':'server1',
            'mail.account.account1.server':'server1','mail.server.server1.type':'none',
            'mail.server.server1.hostname':'Local Folders','mail.server.server1.name':'Local Folders',
            'mail.server.server1.userName':'nobody','mail.server.server1.directory':str(output),
            'mail.server.server1.storeContractID':'@mozilla.org/msgstore/berkeleystore;1',
            'mail.shell.checkDefaultClient':False,'mailnews.start_page.enabled':False,
            'mail.provider.enabled':False,'mailnews.auto_config_url':'',
            'app.update.auto':False,'datareporting.policy.dataSubmissionEnabled':False,
        }
        (profile/'user.js').write_text(''.join(f'user_pref({json.dumps(k)}, {json.dumps(v)});\n' for k,v in prefs.items()))
        for epoch in range(2):
            with open(base/'tb.log','w') as log:
                process=subprocess.Popen(['thunderbird','--headless','--no-remote','--profile',str(profile),
                                          '--marionette','--remote-allow-system-access'],stdout=log,stderr=log,
                                         env={**os.environ,'MOZ_HEADLESS':'1'})
                try:
                    deadline=time.monotonic()+40
                    while True:
                        try:
                            sock=socket.create_connection(('127.0.0.1',port),timeout=2); break
                        except OSError:
                            if time.monotonic()>deadline or process.poll() is not None:
                                raise RuntimeError((base/'tb.log').read_text()[-4000:])
                            time.sleep(.2)
                    sock.settimeout(40)
                    client=Marionette(sock)
                    client.call('WebDriver:NewSession',{'capabilities':{}})
                    client.call('Marionette:SetContext',{'value':'chrome'})
                    result=client.js('''
                      var {MailServices} = ChromeUtils.importESModule("resource:///modules/MailServices.sys.mjs");
                      var root = MailServices.accounts.localFoldersServer.rootFolder;
                      return {version:Services.appinfo.version, folders:Array.from(root.subFolders, f=>f.name)};
                    ''')
                    print(json.dumps(result))
                    assert result['value']['folders']==['Import','Trash','Unsent Messages']
                    result=client.js('''
                      var done=arguments[arguments.length-1];
                      var {MailServices}=ChromeUtils.importESModule("resource:///modules/MailServices.sys.mjs");
                      var root=MailServices.accounts.localFoldersServer.rootFolder;
                      var folder=root.getChildNamed("Import");
                      try { folder.QueryInterface(Ci.nsIMsgLocalMailFolder).getDatabaseWithReparse({
                        OnStartRunningUrl() {},
                        OnStopRunningUrl(url,status) {done({status, total:folder.getTotalMessages(false),
                          unread:folder.getNumUnread(false), messages:Array.from(folder.messages,h=>({subject:h.subject,flags:h.flags,date:h.dateInSeconds,keywords:h.getStringProperty('keywords')})),
                          children:Array.from(folder.subFolders,f=>f.name)});}
                      }, null); } catch(e) { if (e.result !== Cr.NS_ERROR_NOT_INITIALIZED) throw e; }
                    ''',asynchronous=True)
                    print(json.dumps(result))
                    parsed=result['value']
                    assert parsed['status']==0 and parsed['total']==5 and parsed['unread']==3
                    assert [m['flags'] for m in parsed['messages']]==[0,1,7,4096,0]
                    assert all(m['date']==1546300800 for m in parsed['messages'])
                    assert parsed['messages'][1]['keywords']=='$label1'
                    assert set(parsed['children'])=={'Empty','Projects','שלום'}
                    bodies=client.js("""
                      var {MailServices}=ChromeUtils.importESModule('resource:///modules/MailServices.sys.mjs');
                      var f=MailServices.accounts.localFoldersServer.rootFolder.getChildNamed('Import');
                      return Array.from(f.messages,h=>{
                        var stream=f.getMsgInputStream(h,{});
                        var reader=Cc['@mozilla.org/scriptableinputstream;1'].createInstance(Ci.nsIScriptableInputStream);
                        reader.init(stream); var text='';
                        while(reader.available()) text+=reader.read(reader.available());
                        reader.close(); return text;
                      });
                    """)
                    assert all('From bare\n>From quoted\n' in body for body in bodies['value'])
                    compacted=client.js("""
                      var done=arguments[arguments.length-1];
                      var {MailServices}=ChromeUtils.importESModule('resource:///modules/MailServices.sys.mjs');
                      var f=MailServices.accounts.localFoldersServer.rootFolder.getChildNamed('Import');
                      f.compact({OnStartRunningUrl(){},OnStopRunningUrl(url,status){
                        done({status,total:f.getTotalMessages(false),unread:f.getNumUnread(false)});
                      }},null);
                    """,asynchronous=True)
                    print(json.dumps({'compaction':compacted}))
                    assert compacted['value']=={'status':0,'total':5,'unread':3}
                    phases.append({'phase':epoch, 'index':parsed, 'compaction':compacted['value'], 'body_escaping_verified':True})
                    client.call('Marionette:Quit' ,{'flags':['eForceQuit']})
                    sock.close()
                finally:
                    if process.poll() is None:
                        process.terminate()
                        try: process.wait(timeout=10)
                        except subprocess.TimeoutExpired: process.kill(); process.wait()
            for index in output.rglob('*.msf'):
                index.unlink()  # Disposable test profile only; force index reconstruction.
        report={'thunderbird':subprocess.check_output(['thunderbird','--version'],text=True).strip(), 'phases':phases}
        (Path(__file__).resolve().parents[1]/'docs'/'thunderbird-validation.json').write_text(json.dumps(report,indent=2)+'\n')

if __name__=='__main__': main()
