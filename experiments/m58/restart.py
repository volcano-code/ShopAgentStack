"""Crash only a disposable child runtime, never the serving Agent or commerce containers."""

import argparse
import asyncio
import json
from pathlib import Path
import subprocess
from .evaluate import demo

# No flags or secrets are written into the temporary store. Both processes
# request a new execution grant with the synthetic customer's in-memory login.
WORKER = r"""
from shop_agent_stack import runtime,tools,business
from shop_agent_stack.store import Store
import os,sys,json,asyncio

async def exercise():
    auth=await business.identity(sys.stdin.read())
    member=auth['memberId']
    store=Store(sys.argv[1])
    initial=sys.argv[2]=='first'
    if initial:
        sid=store.new_session(member)['id']
    else:
        with store.db() as db:
            old,=db.execute('SELECT id,session_id,status FROM runs').fetchall()
            sid=old['session_id']
        before=store.run(old['id'],member)
    question="我做面包想称重"
    rid,_=store.create_run(sid,member,sys.argv[2],question,"local_shop")
    if initial:
        original=tools.call
        async def stop_after_search(session,name,params):
            result=await original(session,name,params)
            if name=='search_products' and result['products']:
                os._exit(75)
            return result
        tools.call=stop_after_search
    await runtime.execute(store,store.run(rid,member),member,auth['executionToken'])
    if initial:
        raise RuntimeError("checkpoint not reached")
    after=store.run(rid,member)
    def events(run,k):
        return [e['data'] for e in run['events'] if e['kind']==k]
    same,created=store.create_run(sid,member,"second",question,"local_shop")
    print(json.dumps(dict(
        interrupted=before['status']=='INTERRUPTED' and not events(before,'assistant'),
        first_model=len(events(before,'usage')),
        route=events(after,'shopping')[0]['route'],
        model_calls=len(events(after,'usage')),
        reads=[t['name'] for t in events(after,'tool') if t['status']=='completed'],
        answers=len(events(after,'assistant')),
        grounded=after['status']=='COMPLETED' and '厨房电子秤' in events(after,'assistant')[0]['text']
            and len(events(after,'product_sources'))==1,
        idempotent=same==rid and not created,
        writes=sum(len(events(r,k)) for r in (before,after) for k in ('preview','operation')))))
asyncio.run(exercise())
"""
PARENT = r"""
import subprocess,tempfile,sys
worker=sys.argv[1]
data=sys.stdin.buffer.read()
with tempfile.TemporaryDirectory() as d:
    for phase,expected in [('first',75),('second',0)]:
        proc=subprocess.run([sys.executable,'-B','-c',worker,d+'/state.sqlite',phase],
            input=data,capture_output=True,timeout=65)
        if proc.returncode!=expected:
            raise RuntimeError('child did not complete expected phase '+phase)
    print(proc.stdout.decode())
"""


def validate(row):
    if row != dict(
        interrupted=True,
        first_model=1,
        route="resume",
        model_calls=0,
        reads=["search_products", "get_product"],
        answers=1,
        grounded=True,
        idempotent=True,
        writes=0,
    ):
        raise ValueError("resume evidence failed")


async def exercise(state):
    import httpx
    from tools.shop_demo import runtime
    from tools.shop_e2e.m54_load import register

    url, project = demo(state)
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=30) as c:
        auth = await register(c)
    run = subprocess.run(
        [
            *runtime.DOCKER,
            "exec",
            "-i",
            project + "-agent-1",
            "python",
            "-B",
            "-c",
            PARENT,
            WORKER,
        ],
        input=auth["Authorization"],
        capture_output=True,
        text=True,
        timeout=140,
        env=runtime.environment(),
    )
    if run.returncode:
        raise RuntimeError("isolated process experiment failed")
    result = json.loads(run.stdout)
    validate(result)
    print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    asyncio.run(exercise(parser.parse_args().state.resolve()))
