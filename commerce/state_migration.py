"""Move trusted private commerce state into a fresh installation directory."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile

# Historical copies, host launchers and process locks are not runtime inputs.
OMIT = {'backups','verification','recovery','upgrade-backups','release-candidates',
        'harness-backup','harness-local','connector-backups','coordination','ui-releases',
        'runtime.json','service.log','commerce.sqlite','commerce.sqlite-wal','commerce.sqlite-shm','commerce.sqlite-journal',
        'pre-live-connector.sqlite','pre-organization-upgrade.sqlite','pre-planning-upgrade.sqlite'}
FORMAT = 'commerce-private-migration-v1'


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


@contextmanager
def new_directory(target):
    if target.exists() or target.is_symlink():
        raise ValueError('destination_already_exists')
    work = Path(tempfile.mkdtemp(dir=target.parent, prefix='.commerce-transfer-'))
    try:
        yield work
        if target.exists() or target.is_symlink():
            raise ValueError('destination_already_exists')
        work.rename(target)
    finally:
        if work.exists():
            shutil.rmtree(work)


def inventory(root, omit=frozenset(), state=False):
    files = {}
    def visit(directory):
        for entry in directory.iterdir():
            rel = entry.relative_to(root)
            if len(rel.parts)==1 and (entry.name in omit or state and entry.name.endswith('.lock')):
                continue
            mode = entry.lstat().st_mode
            if stat.S_ISDIR(mode):
                files[rel]=None
                visit(entry)
            elif stat.S_ISREG(mode):
                info=entry.stat()
                files[rel]=(info.st_ino,info.st_size,info.st_mtime_ns,mode & 0o100)
            else:
                raise ValueError('unsupported_link_or_special_file')
    visit(root)
    return files


def copy_entries(source, dest, files):
    dest.mkdir(mode=0o700, exist_ok=True)
    for rel, stamp in files.items():
        if stamp is None:
            (dest/rel).mkdir(mode=0o700, exist_ok=True)
        else:
            shutil.copyfile(source/rel,dest/rel)
            (dest/rel).chmod(0o600 | stamp[-1])


def describe(root):
    return {str(rel): None if stamp is None else [digest(root/rel),bool(stamp[-1])]
            for rel,stamp in inventory(root).items()}


def separate(a,b):
    if a.is_relative_to(b) or b.is_relative_to(a):
        raise ValueError('source_and_destination_overlap')


def pack(state, target, assets=()):
    state=state.resolve()
    target=target.absolute()
    if not (state/'commerce.sqlite').is_file() or (state/'commerce.sqlite').is_symlink():
        raise ValueError('database_not_initialized')
    separate(state,target.resolve())
    attachments={}
    for label, path in assets:
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}',label) or label in attachments:
            raise ValueError('invalid_asset_label')
        path=Path(path)
        if path.is_symlink() or not path.is_dir():
            raise ValueError('invalid_asset_directory')
        path=path.resolve()
        separate(path,target.resolve())
        separate(path,state)
        attachments[label]=(path,inventory(path))
    with new_directory(target) as work:
        data=work/'data'
        data.mkdir(mode=0o700)
        files=inventory(state,OMIT,state=True)
        copy_entries(state,data/'state',files)
        # Read the same configuration bytes that will travel with the snapshot.
        cfg=data/'state/config.json'
        config=json.loads(cfg.read_text()) if cfg.exists() else {}
        knowledge=Path(config['knowledge_root']) if config.get('knowledge_root') else None
        notes={}
        if knowledge:
            if not knowledge.is_absolute() or knowledge.is_symlink() or not knowledge.is_dir():
                raise ValueError('invalid_knowledge_root')
            separate(knowledge.resolve(),target.resolve())
            notes=inventory(knowledge)
            copy_entries(knowledge,data/'knowledge',notes)
        if attachments:
            (data/'assets').mkdir(mode=0o700)
            for label,(path,entries) in attachments.items():
                copy_entries(path,data/'assets'/label,entries)
        db_path=data/'state/commerce.sqlite'
        with closing(sqlite3.connect((state/'commerce.sqlite').as_uri()+'?mode=ro',uri=True)) as source, closing(sqlite3.connect(db_path)) as db:
            source.backup(db)
            if db.execute('pragma integrity_check').fetchone()[0]!='ok':
                raise ValueError('database_integrity_failed')
        db_path.chmod(0o600)
        if inventory(state,OMIT,state=True)!=files or (knowledge and inventory(knowledge)!=notes):
            raise ValueError('files_changed_during_snapshot')
        if any(inventory(path)!=entries for path,entries in attachments.values()):
            raise ValueError('assets_changed_during_snapshot')
        manifest=work/'manifest.json'
        manifest.write_text(json.dumps({'format':FORMAT,'entries':describe(data)},sort_keys=True))
        manifest.chmod(0o600)
        return {'manifest_sha256':digest(manifest),'status':'packed'}


def restore(bundle, target, expected):
    separate(bundle.resolve(),target.resolve())
    manifest=bundle/'manifest.json'
    if manifest.is_symlink() or digest(manifest)!=expected:
        raise ValueError('manifest_digest_mismatch')
    contract=json.loads(manifest.read_text())
    source=bundle/'data'
    if source.is_symlink() or contract.get('format')!=FORMAT:
        raise ValueError('invalid_bundle_format')
    with new_directory(target) as work:
        copy_entries(source,work,inventory(source))
        if describe(work)!=contract['entries']:
            raise ValueError('restored_content_mismatch')
        if (work/'knowledge').exists():
            cfg=work/'state/config.json'
            settings=json.loads(cfg.read_text())
            settings['knowledge_root']=str(target.resolve()/'knowledge')
            cfg.write_text(json.dumps(settings,ensure_ascii=False))
        return {'status':'restored','verified_entries':len(contract['entries']),'external_actions':False}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    subs=parser.add_subparsers(dest='command',required=True)
    for name in ('pack','restore'):
        cmd=subs.add_parser(name)
        cmd.add_argument('source',type=Path)
        cmd.add_argument('destination',type=Path)
        if name=='pack':
            cmd.add_argument('--assets',nargs=2,action='append',default=[],metavar=('LABEL','DIRECTORY'))
        if name=='restore':
            cmd.add_argument('--manifest-sha256',required=True)
    args=parser.parse_args()
    os.umask(0o077)
    try:
        result=(pack(args.source,args.destination,args.assets) if args.command=='pack'
                else restore(args.source,args.destination,args.manifest_sha256))
        print(json.dumps(result))
    except (OSError,ValueError,sqlite3.Error) as exc:
        code=str(exc) if type(exc) is ValueError and str(exc).replace('_','').isalpha() else 'private_migration_failed'
        parser.exit(1,json.dumps({'status':'failed','code':code})+'\n')
