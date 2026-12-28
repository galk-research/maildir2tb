#!/usr/bin/env python3
"""Repeatable synthetic end-to-end benchmark; no real mail or profile access."""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from maildir2tb.converter import convert


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--worker',nargs=2,metavar=('SOURCE','TARGET'))
    parser.add_argument('--repeats',type=int,default=3)
    parser.add_argument('--output',type=Path,default=Path('docs/benchmark.json'))
    args=parser.parse_args()
    if args.worker:
        start=time.perf_counter(); summary=convert(*args.worker); elapsed=time.perf_counter()-start
        print(json.dumps(dict(seconds=elapsed,peak_rss_mib=int(next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines() if line.startswith('VmHWM:')))/1024,
                              messages=summary['messages'],source_bytes=summary['source_bytes'])))
        return
    scenarios=[('small',10000,8*1024),('medium',1000,256*1024),('large',64,4*1024*1024)]
    result=dict(python=platform.python_version(),platform=platform.platform(),repeats=args.repeats,
                method='Fresh worker per run; peak RSS from Linux VmHWM; warm local input; 65-byte body lines with two From-quoting lines per ~4 KiB; full conversion, manifest, source checks, read-back verification, fsync and publication; fixture generation and cleanup excluded.',scenarios=[])
    with tempfile.TemporaryDirectory(prefix='maildir-benchmark-') as temp:
        base=Path(temp)
        for name,count,size in scenarios:
            source=base/'Maildir'
            folders=[source]+[source/f'.Folder{i}.Child' for i in range(9)]
            for folder in folders:
                for part in ('cur','new','tmp'): (folder/part).mkdir(parents=True,exist_ok=True)
            for index in range(count):
                header=f'From: sender@example.invalid\nTo: reader@example.invalid\nSubject: synthetic {index}\nMessage-ID: <{index}@example.invalid>\nDate: Tue, 01 Jan 2019 00:00:00 +0000\n\n'.encode()
                line=(b'0123456789abcdef'*4+b'\n')*60+b'>From quoted\nFrom bare\n'
                length=size-len(header)
                body=(line*(length//len(line)+1))[:length-1]+b'\n'
                (folders[index%len(folders)]/'cur'/f'{index:08}:2,FS').write_bytes(header+body)
            runs=[]
            for repetition in range(args.repeats):
                target=base/f'output-{repetition}'
                proc=subprocess.run([sys.executable,__file__,'--worker',str(source),str(target)],check=True,capture_output=True,text=True)
                measurement=json.loads(proc.stdout); runs.append(measurement)
                print(name,repetition+1,json.dumps(measurement),flush=True)
                shutil.rmtree(target)
            seconds=statistics.median(r['seconds'] for r in runs)
            result['scenarios'].append(dict(name=name,messages=count,message_bytes=size,runs=runs,
                median_seconds=seconds,messages_per_second=count/seconds,mib_per_second=count*size/1048576/seconds,
                peak_rss_mib=max(r['peak_rss_mib'] for r in runs)))
            shutil.rmtree(source)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,indent=2)+'\n')

if __name__=='__main__': main()
