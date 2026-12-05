"""Narrow Kubernetes adapter. Only fixed templates and sandbox-labelled Pods."""
from __future__ import annotations
import asyncio
import json
import os
import time
import uuid


class KubernetesBackend:
    def __init__(self):
        from kubernetes import client, config
        config.load_incluster_config()
        self.api = client.CoreV1Api()
        self.namespace = 'mini-agent-sandbox'
        self.image = os.environ['SANDBOX_IMAGE']

    async def list(self):
        result = await asyncio.to_thread(self.api.list_namespaced_pod,self.namespace,label_selector='app=mini-agent-sandbox',_request_timeout=10)
        return [{'name':p.metadata.name,'ready':any(c.type=='Ready' and c.status=='True' for c in p.status.conditions or []),
                 'deleting':p.metadata.deletion_timestamp is not None,
                 'image':p.spec.containers[0].image,
                 'failed':p.status.phase in {'Failed','Succeeded'},
                 'age':time.time()-p.metadata.creation_timestamp.timestamp()} for p in result.items]

    async def create(self):
        name='sandbox-'+uuid.uuid4().hex[:16]
        pod={'apiVersion':'v1','kind':'Pod','metadata':{'name':name,'labels':{'app':'mini-agent-sandbox'}},'spec':{
            'automountServiceAccountToken':False,'enableServiceLinks':False,'restartPolicy':'Never',
            'terminationGracePeriodSeconds':2,
            'securityContext':{'runAsNonRoot':True,'runAsUser':1000,'runAsGroup':1000,'fsGroup':1000,
                               'seccompProfile':{'type':'Localhost','localhostProfile':'mini-agent-offline.json'}},
            'containers':[{'name':'sandbox','image':self.image,'imagePullPolicy':'Never',
                'command':['sleep','infinity'],'resources':{'requests':{'cpu':'50m','memory':'64Mi'},'limits':{'cpu':'1','memory':'1Gi','ephemeral-storage':'1Gi'}},
                'securityContext':{'allowPrivilegeEscalation':False,'readOnlyRootFilesystem':True,'capabilities':{'drop':['ALL']}},
                'readinessProbe':{'exec':{'command':['python','-c','import socket;\ntry: socket.socket(socket.AF_INET); raise SystemExit(1)\nexcept PermissionError: pass']},'initialDelaySeconds':1,'periodSeconds':5},
                'volumeMounts':[{'name':'work','mountPath':'/workspace'},{'name':'tmp','mountPath':'/tmp'}]}],
            'volumes':[{'name':'work','emptyDir':{'sizeLimit':'1Gi'}},{'name':'tmp','emptyDir':{'sizeLimit':'128Mi'}}]}}
        await asyncio.to_thread(self.api.create_namespaced_pod,self.namespace,pod,_request_timeout=10)
        return name

    async def delete(self,name):
        if not name.startswith('sandbox-'): raise ValueError('Invalid sandbox name')
        from kubernetes.client.exceptions import ApiException
        try:
            await asyncio.to_thread(self.api.delete_namespaced_pod,name,self.namespace,grace_period_seconds=0,_request_timeout=10)
        except ApiException as e:
            if e.status!=404: raise

    async def execute(self,name,request):
        return await asyncio.to_thread(self._execute,name,request)

    def _execute(self,name,request):
        from kubernetes.stream import stream
        from kubernetes import client
        api=client.CoreV1Api()
        ws=stream(api.connect_get_namespaced_pod_exec,name,self.namespace,
                  command=['python','-m','mini_agent.execution.runner'],container='sandbox',
                  stderr=True,stdin=True,stdout=True,tty=False,_preload_content=False,_request_timeout=10)
        out,err='', ''
        deadline=time.monotonic()+140
        try:
            payload=json.dumps(request)+'\n'
            for offset in range(0,len(payload),16384):ws.write_stdin(payload[offset:offset+16384])
            while ws.is_open():
                ws.update(timeout=1)
                if ws.peek_stdout(): out+=ws.read_stdout()
                if ws.peek_stderr(): err+=ws.read_stderr()
                if len(out)>100*1024*1024 or len(err)>1024*1024: raise RuntimeError('Sandbox output limit')
                if time.monotonic()>deadline: raise TimeoutError('Sandbox exec timed out')
            if ws.returncode:
                raise RuntimeError('Sandbox runner failed: '+err[-1000:])
            return json.loads(out)
        finally: ws.close()
