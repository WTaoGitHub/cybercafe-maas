"""Operator-only immutable release publishing; no HTTP write endpoint or worker action."""
import argparse,base64,contextlib,fcntl,hashlib,json,os,re,tempfile
from pathlib import Path
from .client import BootstrapError,LocalSettings,ReleaseVerifier,canonical,configured_cluster_id,read_file,SAFE_REVISION,MAX_BYTES


class Publisher:
    def __init__(self,root,settings,key):
        self.root=Path(root);self.settings=settings
        s=self.root.lstat()
        if self.root.is_symlink() or not self.root.is_dir() or s.st_mode&0o077:
            raise BootstrapError('PUBLISH_DIRECTORY_UNTRUSTED')
        self.owner=(s.st_uid,s.st_gid)
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        try:
            self.key=serialization.load_pem_private_key(read_file(key,secret=True),password=None)
            if not isinstance(self.key,Ed25519PrivateKey):raise ValueError()
        except BootstrapError:raise
        except Exception:raise BootstrapError('SIGNING_KEY_INVALID') from None

    @contextlib.contextmanager
    def lock(self):
        fd=os.open(self.root/'publish.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise BootstrapError('PUBLISH_BUSY') from None
            yield
        finally:os.close(fd)

    def atomic(self,path,raw,immutable=False):
        fd,tmp=tempfile.mkstemp(prefix='.publish-',dir=path.parent)
        try:
            os.fchmod(fd,0o600)
            if os.geteuid()==0:os.fchown(fd,*self.owner)
            with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
            if immutable:os.link(tmp,path)
            else:os.replace(tmp,path)
            directory=os.open(path.parent,os.O_RDONLY)
            try:os.fsync(directory)
            finally:os.close(directory)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)

    def publish(self,manifest,registration,rollback_of=None,image_id=None,*,approval=None):
        # Only the release operator can approve a new version/image pair. Never
        # accept an approval from the downloaded manifest or a wildcard range.
        version = manifest.get('gpustack_version')
        if not isinstance(version, str) or not re.fullmatch(r'v2\.(2\.3|3\.[1-9][0-9]*)', version):
            expected = {'image_id': image_id, 'gpustack_version': version,
                        'worker_image_digest': manifest.get('worker_image_digest')}
            if not image_id or approval != expected:
                raise BootstrapError('WORKER_APPROVAL_REQUIRED')
        if self.settings.data.get('cluster_id_from_release'):
            if type(manifest.get('cluster_id')) is not int or manifest['cluster_id'] <= 0:
                raise BootstrapError('RELEASE_SCOPE_MISMATCH')
            manifest = dict(manifest)
        else:
            manifest = {'cluster_id': self.settings.data['cluster_id'], **manifest}
        registration = {'cluster_id': manifest['cluster_id'], **registration}
        with self.lock():return self._publish(manifest,registration,rollback_of,image_id)

    def _publish(self,manifest,registration,rollback_of=None,image_id=None):
        pointer=self.root/'active.json'
        if 'model_nfs' in manifest and image_id is None:
            raise BootstrapError('PUBLISH_NFS_IMAGE_SCOPE_REQUIRED')
        if ('worker_image_pull_policy' in manifest or 'bootstrap_update' in manifest) and image_id is None:
            raise BootstrapError('PUBLISH_IMAGE_SCOPE_INVALID')
        if image_id is not None:
            if (not isinstance(image_id,str) or not SAFE_REVISION.fullmatch(image_id)
                    or manifest.get('compatible_image_ids')!=[image_id]):
                raise BootstrapError('PUBLISH_IMAGE_SCOPE_INVALID')
            images=self.root/'images'
            if images.is_symlink():raise BootstrapError('PUBLISH_DIRECTORY_UNTRUSTED')
            images.mkdir(mode=0o700,exist_ok=True)
            if images.stat().st_mode&0o077:raise BootstrapError('PUBLISH_DIRECTORY_UNTRUSTED')
            if os.geteuid()==0:os.chown(images,*self.owner)
            pointer=images/(image_id+'.json')
            if pointer.is_symlink():raise BootstrapError('PUBLISH_DIRECTORY_UNTRUSTED')
        envelope={'manifest':manifest,'registration':registration,
                  'manifest_signature':{'algorithm':'Ed25519','key_id':self.settings.data['release_key_id'],
                                        'value':base64.b64encode(self.key.sign(canonical(manifest))).decode()}}
        metadata=ReleaseVerifier().verify(self.settings,envelope)
        policy=json.loads((self.root/'policy.json').read_text())
        if not any((g['site_id'],g['batch_id'],configured_cluster_id(g))==
                   (manifest['site_id'],manifest['batch_id'],manifest['cluster_id']) for g in policy['grants']):
            raise BootstrapError('PUBLISH_SCOPE_NOT_CONFIGURED')
        releases=self.root/'releases'
        if releases.is_symlink():raise BootstrapError('PUBLISH_DIRECTORY_UNTRUSTED')
        releases.mkdir(mode=0o700,exist_ok=True)
        if releases.stat().st_mode&0o077:raise BootstrapError('PUBLISH_DIRECTORY_UNTRUSTED')
        if os.geteuid()==0:os.chown(releases,*self.owner)
        raw=canonical(envelope)+b'\n';target=releases/(metadata['revision']+'.json')
        if len(raw)>MAX_BYTES:raise BootstrapError('CONFIG_RESPONSE_TOO_LARGE')
        if image_id and pointer.exists() and self.settings.data.get('bootstrap_update_public_key_file'):
            # /run is cleared on every new clone. Enforce continuity here under
            # the publish lock as well as locally during a single boot.
            from .signed_update import check_sequence
            active = json.loads(pointer.read_bytes())
            if not SAFE_REVISION.fullmatch(active['revision']):
                raise BootstrapError('ACTIVE_RELEASE_INVALID')
            prior = releases/(active['revision']+'.json')
            if prior.is_symlink() or prior.stat().st_size > MAX_BYTES:
                raise BootstrapError('ACTIVE_RELEASE_INVALID')
            data = prior.read_bytes()
            if hashlib.sha256(data).hexdigest() != active['sha256']:
                raise BootstrapError('ACTIVE_RELEASE_INVALID')
            previous = json.loads(data)
            ReleaseVerifier().verify(self.settings, previous)
            check_sequence(previous['manifest'].get('bootstrap_update'), manifest.get('bootstrap_update'))
        if target.is_symlink():raise BootstrapError('REVISION_IMMUTABLE')
        if target.exists():
            if target.read_bytes()!=raw:raise BootstrapError('REVISION_IMMUTABLE')
        else:self.atomic(target,raw,immutable=True)
        self.atomic(pointer,canonical({'revision':metadata['revision'],
                    'sha256':hashlib.sha256(raw).hexdigest()})+b'\n')
        return {'code':'PUBLISHED',**metadata,'rollback_of':rollback_of,'worker_actions':False,**({'image_id':image_id} if image_id is not None else {})}

    def rollback(self,source,new_revision,image_id=None):
        if not SAFE_REVISION.fullmatch(source) or not SAFE_REVISION.fullmatch(new_revision) or source==new_revision:
            raise BootstrapError('ROLLBACK_REVISION_INVALID')
        with self.lock():
            path=self.root/'releases'/(source+'.json')
            if path.is_symlink():raise BootstrapError('PUBLISH_DIRECTORY_UNTRUSTED')
            old=json.loads(path.read_bytes())
            metadata=ReleaseVerifier().verify(self.settings,old)
            if metadata['revision']!=source:raise BootstrapError('ROLLBACK_SOURCE_INVALID')
            manifest={**old['manifest'],'config_revision':new_revision}
            return self._publish(manifest,old['registration'],source,image_id)


def main(argv=None):
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);p.add_argument('--settings',required=True)
    p.add_argument('--signing-key',required=True);sub=p.add_subparsers(dest='action',required=True)
    a=sub.add_parser('publish');a.add_argument('--manifest',required=True);a.add_argument('--registration-file',required=True)
    a.add_argument('--image-id')
    a.add_argument('--worker-approval',help='Operator-approved image_id, gpustack_version and worker_image_digest JSON')
    a=sub.add_parser('rollback');a.add_argument('--source',required=True);a.add_argument('--new-revision',required=True)
    a.add_argument('--image-id')
    a=p.parse_args(argv)
    try:
        publisher=Publisher(a.root,LocalSettings(a.settings),a.signing_key)
        if a.action=='publish':
            approval=json.loads(read_file(a.worker_approval)) if a.worker_approval else None
            result=publisher.publish(json.loads(read_file(a.manifest)),json.loads(read_file(a.registration_file,secret=True)),
                                     image_id=a.image_id,approval=approval)
        else:result=publisher.rollback(a.source,a.new_revision,image_id=a.image_id)
        print(json.dumps(result));return 0
    except BootstrapError as e:print(json.dumps({'code':e.code}));return 1
    except Exception:print(json.dumps({'code':'PUBLISH_FAILED'}));return 1
if __name__=='__main__':raise SystemExit(main())
