"""Authenticated Kit input -> existing SM -> independent QR-paired arm receiver."""
import argparse
import asyncio
import getpass
import json
import ssl
import time
from pathlib import Path

from ..terminal_bindings import node_pb2 as node
from ..terminal_bindings.terminal_client import session
from .bridge import ActionMapping, BridgeConfig, OutputSignal, ProbabilitySmoother, build_policy
from .classification import decode_distribution
from .paired_arm import ArmChannel
from .peripheral_v1_pb2 import DEC_CONTROL_CLASSIFICATION, Envelope
from .presets import load_preset, preset_choices


def default_tls_config():
    labels=('idle','w','a','s','d','r'); colors=('#687580','#167d8d','#d65c5c','#d19a24','#4776b4','#9b6ab0')
    return BridgeConfig(task='arm_five',output_stream_type='Classification',output_stream_name='Paired arm',
        output_protocol_path='classification-v1',mappings=[ActionMapping(k,'left',k,input_value=k,color=c) for k,c in zip(labels,colors)],
        outputs=[OutputSignal(k,k.upper(),1.,[k],color=c) for k,c in zip(labels[1:],colors[1:])])


async def bridge(args, password, *, stop=None, report=None, sent=None, config=None, status=None):
    preset = getattr(args, "preset", None)
    cfg = config or (
        BridgeConfig.load(args.config)
        if getattr(args, "config", None)
        else (load_preset(preset) if preset else default_tls_config())
    )
    cfg.validate()
    mapping=(json.loads(Path(args.mapping).read_text(encoding='utf-8')) if args.mapping else {o.signal:o.action for o in cfg.outputs if o.enabled})
    if not isinstance(mapping,dict) or not mapping or any(k not in {'W','A','S','D','R','IDLE'} for k in mapping.values()) or mapping.get('idle','IDLE')!='IDLE':
        raise ValueError('Map class labels to W/A/S/D/R/IDLE; idle must not move')
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT); ctx.hostname_checks_common_name=False
    ctx.load_verify_locations(cafile=str(args.certs/'rootCA.crt'))
    ctx.load_cert_chain(args.certs/'terminal.crt',args.certs/'terminal.key',password=password)
    reader,writer=await asyncio.wait_for(asyncio.open_connection(args.host,args.port,ssl=ctx,server_hostname=args.server_name),8)
    model=None; seq=0; scores={}; last=0.; policy=None; smoother=None; retired=set()
    def sample(message):
        nonlocal model,seq,scores,last,policy,smoother
        if message.decoder.type!=DEC_CONTROL_CLASSIFICATION: return
        data=message.SerializeToString(); sid,n,values=decode_distribution(data,node.NODE_ROBOTARM)
        age=(time.time_ns()//1000-message.timestamp)/1e6
        if not -.01 <= age <= cfg.stale_after_s: raise ValueError('stale or future classification timestamp')
        cls=Envelope.FromString(data).decoder.classification
        info=cls.stream
        identity=(sid,tuple(cls.action_names),info.SerializeToString(deterministic=True))
        if model is not None and model[0]==sid and n<=seq: raise ValueError('non-increasing sequence')
        if sid in retired: raise ValueError('retired classification session')
        if model!=identity:
            if model and model[0]!=sid: retired.add(model[0])
            policy=build_policy(cfg); smoother=ProbabilitySmoother(cfg.smoother_type,dict(cfg.smoother_config,fixed_alpha=cfg.alpha)); model=identity
            if status: status('connected', ' · '.join(filter(None,(info.source_id,info.model_version,', '.join(values)))))
        seq=n; last=time.monotonic()-max(0.,age)
        if args.mapping:
            selected=values
        else:
            selected={m.signal:values.get(m.input_value or m.signal,0.) for m in cfg.mappings if m.input_mode!='disabled'}
        if not selected: raise ValueError('No enabled classes')
        scores=dict(zip(selected,smoother.update(tuple(selected.values()),last),strict=True))
        if report: report(selected)
    upstream=asyncio.create_task(session(reader,writer,node.NODE_ROBOTARM,'SM Bridge',0,False,sample))
    channel=None
    try:
        channel=await asyncio.to_thread(ArmChannel,args)
        while not upstream.done() and not (stop and stop.is_set()):
            now=time.monotonic(); stale=now-last>cfg.stale_after_s
            action='idle'
            if policy is not None: action=policy.update(scores,now,stale=stale)
            elif scores and not stale: action=max(scores,key=scores.get)
            key='IDLE' if stale or not any(scores.values()) else mapping.get(action,'IDLE')
            await asyncio.to_thread(channel.send,key)
            if sent: sent({action:1.} if key!='IDLE' else {})
            await asyncio.sleep(1/min(max(cfg.output_rate_hz,10),100))
        if upstream.done(): await upstream
    finally:
        upstream.cancel(); writer.close()
        try:
            if channel: await asyncio.to_thread(channel.close)
        finally: await asyncio.gather(upstream,return_exceptions=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('host','server-name'): parser.add_argument('--'+key,required=True)
    parser.add_argument('--port',type=int,default=15215)
    for key in ('certs','arm-ca','arm-cert','arm-key'): parser.add_argument('--'+key,type=Path,required=True)
    parser.add_argument('--arm-host',default='127.0.0.1')
    parser.add_argument('--arm-port',type=int,default=18765)
    parser.add_argument('--mapping',type=Path)
    source=parser.add_mutually_exclusive_group()
    source.add_argument('--config',type=Path)
    source.add_argument('--preset',choices=preset_choices())
    args=parser.parse_args()
    args.arm_password=getpass.getpass('Downstream SM key password: ')
    asyncio.run(bridge(args,getpass.getpass('Upstream terminal key password: ')))


if __name__=='__main__': main()
