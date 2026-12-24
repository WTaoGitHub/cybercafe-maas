"""Explicit original GPUStack Docker worker launch, with no stop/remove/reboot operations."""
import hashlib,json,os,platform,secrets,socket,stat,subprocess,time,urllib.request
from pathlib import Path
from .client import (BootstrapError,LocalState,HTTPSConfigFetcher,ReleaseVerifier,atomic_json,atomic_bytes,
                     read_file,NoRedirect,DISKLESS_POLICY,https_opener)
from . import execution,storage,registry,handoff,worker_limits

NAME='maas-gpustack-worker'
LABEL='com.cybercafe.maas.bootstrap'
LAYOUT_VERSION='model-storage-v1'
WORKER_CA='/run/maas-worker-server-ca.pem'
LAYOUT_KEYS=('GPUSTACK_CACHE_DIR','GPUSTACK_RUNTIME_DEPLOY_MIRRORED_DEPLOYMENT',
             'GPUSTACK_RUNTIME_DEPLOY_MIRRORED_NAME','GPUSTACK_RUNTIME_DEPLOY_MIRRORED_DEPLOYMENT_IGNORE_VOLUMES')

# Only fixed probe names may enter the boot journal. Arguments can contain credentials.
DOCKER_PROBES = {'image': 'DOCKER_IMAGE_INSPECT', 'inspect': 'DOCKER_INSPECT',
                 'info': 'DOCKER_INFO', 'ps': 'DOCKER_PS'}
HOST_PROBES = {'nvidia-container-cli': 'NVIDIA_CONTAINER_INFO', 'nvidia-smi': 'NVIDIA_SMI',
               'findmnt': 'FINDMNT'}


def run(args, optional=False):
    probe = DOCKER_PROBES.get(args[1]) if args[0] == 'docker' else HOST_PROBES.get(args[0])
    prefix = f'RUNTIME_PROBE_{probe}' if probe else 'RUNTIME_COMMAND'
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        raise BootstrapError(prefix + '_TIMEOUT') from None
    except OSError:
        raise BootstrapError(prefix + '_UNAVAILABLE') from None
    if result.returncode:
        # A failed inspection of daemon state must not authorize a new identity.
        if optional or probe == 'DOCKER_IMAGE_INSPECT':
            message = result.stderr.strip().removeprefix('Error response from daemon: ').removeprefix('Error: ')
            missing = {f'no such {kind}: {args[-1]}'.lower() for kind in ('object', 'container', 'image')}
            if message.lower() in missing:
                if optional:
                    return None
                raise BootstrapError('PINNED_WORKER_IMAGE_UNAVAILABLE')
        raise BootstrapError(prefix + '_FAILED')
    return result.stdout.strip()


def guard_clone_host():
    host=platform.node().lower()
    # Administrator identifies TOWER as image maintenance; cover newly named templates.
    if host=='tower' or host.startswith('tower-'):
        raise BootstrapError('PROTECTED_HOST_WORKER_FORBIDDEN')
    if os.geteuid()!=0 or platform.system()!='Linux':
        raise BootstrapError('LINUX_ROOT_REQUIRED')


def ensure_worker_image(settings, envelope):
    """Called after verification of the signed release and the native server."""
    manifest = envelope['manifest']
    image = manifest['worker_image_digest']
    inspect = ['docker', 'image', 'inspect', image]
    data = run(inspect, optional=True)
    if data is None and manifest.get('worker_image_pull_policy') == 'IfNotPresent':
        access = registry.validate(settings, envelope)
        registry.prepare(settings, envelope)
        try:
            result = subprocess.run(
                ['docker', '--config', access['auth_dir'], 'pull', '--quiet', '--platform=linux/amd64', image],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=420)
        except subprocess.TimeoutExpired:
            raise BootstrapError('WORKER_IMAGE_PULL_TIMEOUT') from None
        except OSError:
            raise BootstrapError('WORKER_IMAGE_PULL_FAILED') from None
        if result.returncode:
            raise BootstrapError('WORKER_IMAGE_PULL_FAILED')
        data = run(inspect, optional=True)
    if data is None:
        raise BootstrapError('PINNED_WORKER_IMAGE_UNAVAILABLE')
    row = json.loads(data)[0]
    if image not in (row.get('RepoDigests') or []):
        raise BootstrapError('WORKER_IMAGE_DIGEST_MISMATCH')
    if 'worker_image_pull_policy' in manifest and (row.get('Os'), row.get('Architecture')) != ('linux', 'amd64'):
        raise BootstrapError('WORKER_IMAGE_PLATFORM_MISMATCH')


class NativeDockerWorker:
    def guard(self):guard_clone_host()

    def desired_layout(self,settings,envelope):
        image=envelope['manifest']['worker_image_digest']
        row=json.loads(run(['docker','image','inspect',image]))[0]
        defaults=dict(e.split('=',1) for e in row['Config'].get('Env',[]) if '=' in e)
        key='GPUSTACK_RUNTIME_DEPLOY_MIRRORED_DEPLOYMENT_IGNORE_VOLUMES'
        ignore={p.strip() for p in defaults.get(key,'').split(';') if p.strip()}
        ignore.add('/var/lib/gpustack')
        models,cache=storage.paths(settings.data)
        access=registry.validate(settings,envelope)
        if access:ignore.add(registry.TARGET)
        spec={'version':LAYOUT_VERSION,'env':dict(zip(LAYOUT_KEYS,[str(cache),'true',NAME,';'.join(sorted(ignore))])),
              'mounts':sorted([{'source':str(Path(settings.data['worker_data_dir'])),'target':'/var/lib/gpustack','rw':True},
                  {'source':'/var/run/docker.sock','target':'/var/run/docker.sock','rw':True},
                  {'source':str(models),'target':str(models),'rw':False},
                  {'source':str(cache),'target':str(cache),'rw':True}],key=lambda x:x['target'])}
        if access:
            spec['version']='registry-access-v1'
            spec['env']['DOCKER_CONFIG']=registry.TARGET
            spec['env']['GPUSTACK_RUNTIME_DEPLOY_IMAGE_PULL_POLICY']='IfNotPresent'
            spec['mounts'].append({'source':access['auth_dir'],'target':registry.TARGET,'rw':False})
            spec['mounts'].sort(key=lambda x:x['target'])
        if envelope['manifest']['worker_name_policy']==DISKLESS_POLICY:
            spec['version']='gpu-external-id-v1'
            spec['env']['SSL_CERT_FILE']=WORKER_CA
            key='GPUSTACK_RUNTIME_DEPLOY_MIRRORED_DEPLOYMENT_IGNORE_VOLUMES'
            spec['env'][key]=';'.join(sorted(ignore|{WORKER_CA}))
            spec['mounts'].append({'source':settings.data['tls_certificate_file'],'target':WORKER_CA,'rw':False})
            spec['mounts'].sort(key=lambda x:x['target'])
        spec['sha256']=hashlib.sha256(json.dumps(spec,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        return spec

    def validate_layout(self,settings,envelope,current):
        spec=self.desired_layout(settings,envelope)
        if current:
            if current.get('layout')!=spec:raise BootstrapError('NEEDS_MAINTENANCE')
            storage.status(settings,manifest=envelope['manifest'])
            registry.status(settings,envelope)
        return {'layout_version':spec['version'],'layout_sha256':spec['sha256']}

    def inspect(self):
        raw=run(['docker','inspect',NAME],optional=True)
        if raw is None:return None
        try:
            row=json.loads(raw)[0];labels=row['Config'].get('Labels') or {}
            if labels.get(LABEL)!='worker-v1':raise BootstrapError('WORKER_NAME_COLLISION')
            env=dict(e.split('=',1) for e in row['Config'].get('Env',[]) if '=' in e)
            mounts=[]
            for m in row['Mounts']:
                if m['Type']!='bind':raise BootstrapError('NEEDS_MAINTENANCE')
                mounts.append({'source':m['Source'],'target':m['Destination'],'rw':m['RW']})
            keys=(*LAYOUT_KEYS,'DOCKER_CONFIG','GPUSTACK_RUNTIME_DEPLOY_IMAGE_PULL_POLICY')
            if labels.get(LABEL+'.session-id'):keys+=('SSL_CERT_FILE',)
            return {'running':row['State']['Running'],'fingerprint':labels.get(LABEL+'.fingerprint'),
                    'id':row['Id'],'status':row['State']['Status'],'session_id':labels.get(LABEL+'.session-id'),
                    'layout':{'version':labels.get(LABEL+'.layout-version'),'sha256':labels.get(LABEL+'.layout-sha256'),
                              'mounts':sorted(mounts,key=lambda x:x['target']),
                              'env':{k:env[k] for k in keys if k in env}}}
        except BootstrapError:raise
        except Exception:raise BootstrapError('RUNTIME_STATE_INVALID') from None

    def check_environment(self,settings,envelope):
        if platform.machine()!=settings.data['architecture']:raise BootstrapError('ARCHITECTURE_MISMATCH')
        info=json.loads(run(['docker','info','--format','{{json .}}']))
        if 'nvidia' not in info.get('Runtimes',{}):raise BootstrapError('NVIDIA_RUNTIME_UNAVAILABLE')
        run(['nvidia-container-cli','info'])
        gpu=run(['nvidia-smi','--query-gpu=uuid,driver_version','--format=csv,noheader'])
        lines=gpu.splitlines()
        if len(lines)!=1 or not lines[0].split(',')[0].strip().startswith('GPU-'):
            raise BootstrapError('SINGLE_GPU_REQUIRED')
        ids=run(['docker','ps','-aq']).split()
        if ids:
            for c in json.loads(run(['docker','inspect',*ids])):
                if c['Name'].lstrip('/')==NAME:continue
                if approved_stopped_backup(c,settings,envelope):continue
                env=c['Config'].get('Env') or [];cmd=c['Config'].get('Cmd') or []
                if any(x.startswith('GPUSTACK_SERVER_URL=') and x.split('=',1)[1] for x in env) or '--server-url' in cmd:
                    raise BootstrapError('OTHER_WORKER_PRESENT')
        from urllib.parse import urlsplit
        u=urlsplit(envelope['manifest']['server_url'])
        try:
            with socket.create_connection((u.hostname,u.port or (443 if u.scheme=='https' else 80)),timeout=3):pass
        except OSError:raise BootstrapError('NATIVE_SERVER_UNREACHABLE') from None
        if envelope['manifest']['worker_name_policy']==DISKLESS_POLICY:
            try:
                with https_opener(settings).open(envelope['manifest']['server_url']+'/version',timeout=3) as response:
                    version=json.loads(response.read(1024)).get('version')
            except (OSError,ValueError,AttributeError):raise BootstrapError('NATIVE_TLS_PREFLIGHT_FAILED') from None
            if version!=envelope['manifest']['gpustack_version']:
                raise BootstrapError('NATIVE_VERSION_MISMATCH')
        ensure_worker_image(settings, envelope)
        return lines[0].split(',')[0].strip()

    def check_diskless_storage(self,settings):
        data=private_native_directory(settings)
        for path in (Path(settings.data['state_dir']),data):
            if path.resolve()!=path or run(['findmnt','-n','-o','FSTYPE','--target',str(path)])!='tmpfs':
                raise BootstrapError('DISKLESS_TMPFS_REQUIRED')

    def create(self,settings,envelope,metadata,identity,env_file):
        private_native_directory(settings)
        storage.prepare(settings,manifest=envelope['manifest'])
        registry.prepare(settings,envelope)
        layout=self.desired_layout(settings,envelope)
        # Keep restart=no so daemon/host startup cannot bypass the next bootstrap configuration check.
        image=envelope['manifest']['worker_image_digest']
        args=['docker','create','--name',NAME,'--label',LABEL+'=worker-v1',
             '--label',LABEL+'.fingerprint='+metadata['fingerprint'],
             '--label',LABEL+'.layout-version='+layout['version'],
             '--label',LABEL+'.layout-sha256='+layout['sha256'],
             '--pull=never','--restart=no','--privileged','--gpus','all','--network','host',
             '--ulimit','nofile=65535:65535','--env-file',str(env_file)]
        for key,value in layout['env'].items():args+=['--env',key+'='+value]
        if identity.get('session_id'):
            args+=['--label',LABEL+'.session-id='+identity['session_id']]
        for mount in layout['mounts']:
            args+=['--volume',mount['source']+':'+mount['target']+('' if mount['rw'] else ':ro')]
        run(args+[image])

    def start(self, settings=None, manifest=None):
        try:
            config = manifest.get('worker_runtime') if manifest else None
            if config is None and (manifest or {}).get('worker_name_policy') != DISKLESS_POLICY:
                worker_limits.install_before_start(NAME)
            elif config is not None:
                directory = execution.local_directory(settings) if 'execution' in config else None
                worker_limits.install_before_start(NAME, config=config, execution_directory=directory)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            raise BootstrapError('WORKER_RUNTIME_LIMITS_INSTALL_FAILED') from error
        run(['docker','start',NAME])

    def registered(self,settings,envelope,identity):
        data=Path(settings.data['worker_data_dir'])
        if identity.get('worker_name_policy') == DISKLESS_POLICY:
            secure_worker_bind(settings, identity)
        if not data.exists() or data.stat().st_mode&0o077:return None
        try:
            # Native GPUStack may create mode644 files; directory700 protects their contents.
            token=read_file(data/'worker_token').decode().strip()
            uuid=read_file(data/'worker_uuid').decode().strip()
            name=read_file(data/'worker_name').decode().strip()
            if name!=identity['worker_name'] or not token or not uuid:return None
            url=envelope['manifest']['server_url']+'/v2/workers?me=true'
            diskless=identity.get('worker_name_policy')==DISKLESS_POLICY
            opener=(https_opener(settings) if diskless else
                    urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect()))
            req=urllib.request.Request(url,headers={'Authorization':'Bearer '+token})
            with opener.open(req,timeout=3) as r:
                raw=r.read(1024*1024+1)
                if len(raw)>1024*1024:return None
                rows=json.loads(raw)['items']
            if len(rows)!=1:return None
            w=rows[0]
            # v2.2.3 WorkerPublic excludes worker_uuid. The individual worker
            # token authenticates ?me=true; require the server's explicit me flag.
            expected_cluster = identity['cluster_id']
            if (w.get('me') is not True or w['cluster_id'] != expected_cluster
                    or expected_cluster != envelope['manifest']['cluster_id'] or w['name'] != name):
                return None
            if diskless:
                devices=(w.get('status') or {}).get('gpu_devices') or []
                if (w.get('id')!=identity['worker_id'] or w.get('external_id')!=identity['gpu_uuid']
                        or len(devices)!=1 or handoff.gpu_uuid(devices[0].get('uuid'))!=identity['gpu_uuid']
                        or w.get('state')!='ready' or w.get('unreachable') is not False):return None
            return {'worker_id':w['id'],'worker_name':name,'cluster_id':w['cluster_id'],'native_state':w['state']}
        except Exception:return None


def identity_for(state,settings,cluster_id=None):
    expected_cluster = settings.data['cluster_id'] if cluster_id is None else cluster_id
    identity=state.read('identity.json')
    if identity:
        if identity.get('cluster_id')!=expected_cluster:
            raise BootstrapError('NATIVE_CLUSTER_CHANGE_REQUIRES_REPROVISION')
        if not isinstance(identity.get('worker_name'),str) or not identity['worker_name'].startswith('e5-'):
            raise BootstrapError('LOCAL_IDENTITY_INVALID')
        return identity
    data=Path(settings.data['worker_data_dir'])
    if data.exists() and any(data.iterdir()):raise BootstrapError('NATIVE_IDENTITY_WITHOUT_LOCAL_OWNER')
    identity={'worker_name':'e5-'+secrets.token_hex(12),'cluster_id':expected_cluster}
    atomic_json(state.root/'identity.json',identity)
    return identity


def approved_stopped_backup(container,settings,envelope):
    """Only an explicit root-private maintenance receipt permits an old worker.

    A diskless migration can name the stopped legacy container and its old
    identity volume. The new worker continues to use its separate tmpfs volume.
    """
    receipt=Path(settings.data['state_dir'])/'maintenance-backups.json'
    if not receipt.exists():return False
    approved=json.loads(read_file(receipt,secret=True))
    data_dir=settings.data['worker_data_dir']
    labels=container['Config'].get('Labels') or {}
    if approved.get('schema_version')==1:
        if container['Id'] not in approved.get('container_ids',[]):return False
    elif approved.get('schema_version')==2:
        if (envelope['manifest']['worker_name_policy']!=DISKLESS_POLICY
                or approved.get('container_id')!=container['Id'] or LABEL+'.session-id' in labels):
            return False
        legacy_dir=approved.get('legacy_worker_data_dir')
        if not isinstance(legacy_dir,str):return False
        legacy_path=Path(legacy_dir)
        if (not legacy_path.is_absolute() or legacy_path==Path('/') or legacy_path==Path(data_dir)
                or legacy_path.resolve()!=legacy_path or str(legacy_path)!=legacy_dir):
            return False
        data_dir=legacy_dir
    else:return False
    if container['State']['Running'] or container['HostConfig']['RestartPolicy']['Name']!='no':return False
    if labels.get(LABEL)!='worker-v1':return False
    if container['Config']['Image']!=envelope['manifest']['worker_image_digest']:return False
    return any(m.get('Type')=='bind' and m['Source']==data_dir and
               m['Destination']=='/var/lib/gpustack' for m in container['Mounts'])


def write_env(path,envelope,identity,permit=None):
    # Docker env-file is data, never sourced by a shell. Token syntax is verified before here.
    values={'GPUSTACK_SERVER_URL':envelope['manifest']['server_url'],
            'GPUSTACK_TOKEN':permit if permit is not None else envelope['registration']['token'],
            'GPUSTACK_DATA_DIR':'/var/lib/gpustack','GPUSTACK_WORKER_NAME':identity['worker_name'],
            'GPUSTACK_WORKER_PORT':'10150','GPUSTACK_WORKER_METRICS_PORT':'10151'}
    text=''.join(k+'='+v+'\n' for k,v in values.items())
    if any('\n' in v or '\r' in v for v in values.values()):raise BootstrapError('ENV_VALUE_INVALID')
    # Secret file gets the same atomic/permission handling as JSON, then an atomic format conversion.
    import tempfile
    fd,tmp=tempfile.mkstemp(prefix='.worker-env-',dir=path.parent)
    try:
        os.fchmod(fd,0o600)
        with os.fdopen(fd,'w') as f:f.write(text);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def secure_worker_bind(settings, identity):
    """2.3.1 sets 0711 for embedded Postgres. This bind is Worker-only."""
    root = Path(settings.data['state_dir'])
    data = Path(settings.data['worker_data_dir'])
    if data != root/'gpustack-worker' or not data.exists():
        return
    if data.resolve() != data or not root.is_absolute():
        raise BootstrapError('NATIVE_DIRECTORY_UNTRUSTED')
    parent = root.lstat()
    if parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
        raise BootstrapError('NATIVE_DIRECTORY_UNTRUSTED')
    fd = os.open(data, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.geteuid():
            raise BootstrapError('NATIVE_DIRECTORY_UNTRUSTED')
        if stat.S_IMODE(st.st_mode) == 0o711:
            if read_file(data/'external_id', secret=True) != handoff.gpu_uuid(identity['gpu_uuid']).encode():
                raise BootstrapError('LOCAL_IDENTITY_INVALID')
            os.fchmod(fd, 0o700)
    finally:
        os.close(fd)


def private_native_directory(settings):
    data=Path(settings.data['worker_data_dir'])
    if data.resolve()!=data:raise BootstrapError('NATIVE_DIRECTORY_UNTRUSTED')
    data.mkdir(mode=0o700,parents=True,exist_ok=True)
    st=data.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_mode&0o077 or st.st_uid not in (0,os.geteuid()):
        raise BootstrapError('NATIVE_DIRECTORY_UNTRUSTED')
    return data


def start_worker(runtime, settings, manifest):
    if 'worker_runtime' in manifest or isinstance(runtime, NativeDockerWorker):
        runtime.start(settings, manifest)
    else:
        runtime.start()


def start_diskless(runtime,state,settings,envelope,metadata,target,current,gpu,permit_fetcher):
    gpu=handoff.gpu_uuid(gpu)
    stored=state.read('identity.json')
    if (current and current['running'] and stored and stored.get('gpu_uuid') == gpu
            and stored.get('session_id') == current.get('session_id')
            and stored.get('fingerprint') == metadata['fingerprint']):
        secure_worker_bind(settings, stored)
    runtime.check_diskless_storage(settings)
    data=private_native_directory(settings)
    external=data/'external_id'
    cluster=metadata['cluster_id']
    if stored is not None:
        if (stored.get('worker_name_policy')!=DISKLESS_POLICY or stored.get('gpu_uuid')!=gpu
                or stored.get('worker_name')!=gpu or stored.get('cluster_id')!=cluster
                or stored.get('fingerprint')!=metadata['fingerprint']
                or not handoff.positive_id(stored.get('worker_id'))):
            raise BootstrapError('LOCAL_IDENTITY_INVALID')
    if current:
        if (not stored or not stored.get('session_id') or current.get('session_id')!=stored['session_id']
                or read_file(external,secret=True)!=gpu.encode()):
            raise BootstrapError('LOCAL_IDENTITY_INVALID')
        if current['running']:
            execution.prepare(settings,envelope['manifest'],gpu=gpu)
            if isinstance(runtime, NativeDockerWorker) and execution.witness_routes(envelope['manifest'].get('worker_runtime', {'images': []})):
                run(['systemctl','start','maas-pp-runtime-witness.service'])
            return stored,None
        if current['status']!='created':raise BootstrapError('HANDOFF_REPROVISION_REQUIRED')
    if any(path!=external for path in data.iterdir()) or (not stored and (external.exists() or external.is_symlink())):
        raise BootstrapError('HANDOFF_REPROVISION_REQUIRED')
    if (external.exists() or external.is_symlink()) and read_file(external,secret=True)!=gpu.encode():
        raise BootstrapError('LOCAL_IDENTITY_INVALID')

    result=permit_fetcher.fetch(settings,envelope['manifest'],gpu)
    token=handoff.check_permit(result,cluster,gpu,stored['session_id'] if stored else result['session_id'],
                               stored['worker_id'] if stored else None)
    identity={'cluster_id':cluster,'worker_id':result['worker_id'],'worker_name':gpu,'gpu_uuid':gpu,
              'worker_name_policy':DISKLESS_POLICY,'session_id':result['session_id'],
              'fingerprint':metadata['fingerprint'],'permit_sha256':handoff.permit_fingerprint(token)}
    if stored is not None and stored!=identity:raise BootstrapError('LOCAL_IDENTITY_INVALID')
    execution.prepare(settings,envelope['manifest'],result,gpu=gpu)
    if isinstance(runtime, NativeDockerWorker) and execution.witness_routes(envelope['manifest'].get('worker_runtime', {'images': []})):
        run(['systemctl','start','maas-pp-runtime-witness.service'])
    if not current:
        atomic_json(state.root/'identity.json',identity)
        if not external.exists():atomic_bytes(external,gpu.encode())
        env=target.parent/'worker.env'
        try:
            write_env(env,envelope,identity,permit=token)
            runtime.create(settings,envelope,metadata,identity,env)
        finally:
            env.unlink(missing_ok=True)
    # The native worker consumes the permit on first start. A created container
    # can retry Docker start, while exited containers require a new session.
    handoff.check_permit(result,cluster,gpu,identity['session_id'],identity['worker_id'])
    start_worker(runtime,settings,envelope['manifest'])
    return identity,result.get('shutdown_event_credential')


def apply(settings,trigger='manual',fetcher=None,backend=None,timeout=30,sleeper=time.sleep,permit_fetcher=None):
    if trigger not in ('boot','manual'):raise BootstrapError('TRIGGER_INVALID')
    runtime=backend or NativeDockerWorker();runtime.guard()
    state=LocalState(settings.data['state_dir'])
    with state.lock() as lock_fd:
        try:
            envelope=(fetcher or HTTPSConfigFetcher()).fetch(settings)
            metadata=ReleaseVerifier().verify(settings,envelope)
            current=runtime.inspect()
            applied=state.read('applied.json')
            if applied and applied['cluster_id']!=metadata['cluster_id']:
                raise BootstrapError('NATIVE_CLUSTER_CHANGE_REQUIRES_REPROVISION')
            if current and current['fingerprint']!=metadata['fingerprint']:
                # Includes stopped containers: require operator maintenance/removal, never rm implicitly.
                raise BootstrapError('NEEDS_MAINTENANCE')
            if settings.data.get('bootstrap_update_public_key_file'):
                from .signed_update import check_sequence, launch
                package = envelope['manifest'].get('bootstrap_update')
                check_sequence(state.read('bootstrap-code.json'), package)
                if package is not None:
                    job = dict(settings=dict(data=settings.data, base=settings.base), trigger=trigger,
                               envelope=envelope, metadata=metadata, current=current, applied=applied, timeout=timeout)
                    launch(state, package, lock_fd, job)
                    result = state.read('applied.json')
                    if (not result or result.get('fingerprint') != metadata['fingerprint']
                            or result.get('code') not in ('APPLIED', 'UNCHANGED')):
                        raise BootstrapError('BOOTSTRAP_UPDATE_START_FAILED')
                    atomic_json(state.root/'bootstrap-code.json', {k: package[k] for k in ('sequence','sha256')})
                    return result
            return apply_verified(settings, state, runtime, trigger, envelope, metadata, current,
                                  applied, timeout, sleeper, permit_fetcher)
        except BootstrapError as e:
            atomic_json(state.root/'last-result.json',{'code':e.code,'trigger':trigger})
            raise


def apply_verified(settings, state, runtime, trigger, envelope, metadata, current, applied,
                   timeout=30, sleeper=time.sleep, permit_fetcher=None):
    """Worker implementation entered under the fixed launcher's lock and verified configuration."""
    was_running = bool(current and current['running'])
    # Existing layouts must match before any preparation. A fresh clone
    # needs the image first because its defaults determine the layout.
    if current:
        layout_info=runtime.validate_layout(settings,envelope,current) or {}
    if 'model_nfs' in envelope['manifest']:
        storage.prepare(settings,manifest=envelope['manifest'])
    gpu=runtime.check_environment(settings,envelope)
    if not current:
        layout_info=runtime.validate_layout(settings,envelope,current) or {}
    target=state.prepare(envelope,metadata)
    shutdown_credential=None
    if envelope['manifest']['worker_name_policy']==DISKLESS_POLICY:
        identity,shutdown_credential=start_diskless(runtime,state,settings,envelope,metadata,target,current,gpu,
                                                    permit_fetcher or handoff.WorkerStartFetcher())
    else:
        identity=identity_for(state,settings,metadata['cluster_id'])
        if current is None:
            env=target.parent/'worker.env';write_env(env,envelope,identity)
            runtime.create(settings,envelope,metadata,identity,env)
            # Recover a start failure using this owned container, not another docker create.
            start_worker(runtime,settings,envelope['manifest'])
        elif not current['running']:
            start_worker(runtime,settings,envelope['manifest'])
    deadline=time.monotonic()+timeout
    while True:
        registration=runtime.registered(settings,envelope,identity)
        if registration:break
        if time.monotonic()>=deadline:raise BootstrapError('REGISTRATION_UNCONFIRMED')
        sleeper(min(1,max(0,deadline-time.monotonic())))
    code='UNCHANGED' if was_running and applied and applied['fingerprint']==metadata['fingerprint'] else 'APPLIED'
    result={'code':code,'trigger':trigger,**metadata,**registration,**layout_info}
    if identity.get('session_id'):result.update(session_id=identity['session_id'],gpu_uuid=identity['gpu_uuid'])
    if settings.data.get('shutdown_events') is not None:
        try:
            from .shutdown_events import prepare as prepare_shutdown
            result['shutdown_event']=prepare_shutdown(settings,identity,shutdown_credential)['code']
        except Exception:
            result['shutdown_event']='SHUTDOWN_EVENT_PREPARE_UNAVAILABLE'
    if 'bootstrap_update' in envelope['manifest']:
        package = envelope['manifest']['bootstrap_update']
        result['bootstrap_sequence'] = package['sequence']
    atomic_json(state.root/'applied.json',result)
    atomic_json(state.root/'last-result.json',result)
    return result
