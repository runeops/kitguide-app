#!/usr/bin/env python3
"""Read-only addon inventory and archive audit, verified local backup, pack validation.
No network downloads, Lua execution, addon installation or SavedVariables editing.
Python 3.10+. Run from any working directory. Paths with spaces are supported.
"""
from __future__ import annotations
import argparse
import csv
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid
import zipfile
from datetime import datetime, timezone

try:
    from addon_files import (BAD_EXT, RESERVED, StewardError, audit_archive as _audit_archive, canonical_path,
                             digest, is_link, parse_toc, read_json, safe_path, tree_state, walk_files, write_json)
except ModuleNotFoundError:
    from tools.addon_files import (BAD_EXT, RESERVED, StewardError, audit_archive as _audit_archive, canonical_path,
                                   digest, is_link, parse_toc, read_json, safe_path, tree_state, walk_files, write_json)

ROOT = Path(os.environ["ADDONWELL_STEWARD_ROOT"]).resolve() if os.environ.get("ADDONWELL_STEWARD_ROOT") else Path(__file__).resolve().parents[1]
def utc(): return datetime.now(timezone.utc).isoformat()


def inventory(addons):
    root=safe_path(addons)
    if not root.is_dir():raise StewardError('AddOns directory does not exist.')
    out={'created_at':utc(),'addons_path':str(root),'kind':'static_inventory_not_compatibility_verification','folders':[]}
    for child in sorted(root.iterdir()):
        if is_link(child):
            out['folders'].append({'folder':child.name,'status':'link_not_followed','protected_candidate':True});continue
        if not child.is_dir():continue
        tocs=[]
        for toc in sorted(child.glob('*.toc')):
            if is_link(toc):tocs.append({'file':toc.name,'status':'link_not_read'});continue
            tocs.append({'file':toc.name,'metadata':parse_toc(toc),'sha256':digest(toc)})
        identity=child.name+' '+ ' '.join(str(t.get('metadata',{}).get('Title','')) for t in tocs)
        protected=any(v in identity.casefold() for v in ('wayfarer','emberkeep'))
        out['folders'].append({'folder':child.name,'tocs':tocs,'protected_candidate':protected,'status':'needs_identity_verification' if protected else 'inventoried'})
    return out

def audit_archive(archive, protected=(), max_bytes=None, *, large_tocs=()):
    return _audit_archive(archive, (*protected, 'emberkeep', 'wayfarer'), max_bytes,
                          large_tocs=large_tocs, protected_fragments=('emberkeep', 'wayfarer'))


def check_closed(confirmed):
    if not confirmed:raise StewardError('A verified closed game/updater is required; pass --closed-confirmed only after checking.')
    if os.name=='nt':
        result=subprocess.run(['tasklist','/FO','CSV','/NH'],capture_output=True,text=True,check=True)
        blocked=[]
        for row in csv.reader(io.StringIO(result.stdout)):
            if not row:continue
            n=row[0].casefold()
            if re.match(r'^wow(?:classic|forever)?(?:-64|b)?\.exe$',n) or n in {'instawow.exe','curseforge.exe','wowup.exe','wowup-cf.exe'}:blocked.append(row[0])
        if blocked:raise StewardError('Close game/updaters normally first: '+', '.join(sorted(set(blocked))))
    # Process-name checks cannot identify renamed clients. The agent must also inspect the verified executable path.

def make_snapshot(sources,destination,closed_confirmed=False):
    check_closed(closed_confirmed)
    # KG-01c: destination and sources are compared, and sources recorded, in their canonical spelling (links refused
    # on the spelling given first), so an 8.3 or case alias cannot defeat the overlap checks below. The new
    # destination is its nearest existing ancestor's canonical spelling plus the remaining, checked components.
    dest=canonical_path(destination,must_exist=False)
    if dest.exists():raise StewardError('Use a new empty backup destination; existing backups are never overwritten.')
    parsed={}
    for spec in sources:
        if '=' not in spec:raise StewardError('Sources use Label=directory syntax.')
        label,path=spec.split('=',1)
        if not re.fullmatch(r'[A-Za-z0-9_-]+',label) or label.casefold() in {k.casefold() for k in parsed}:raise StewardError('Source labels must be unique simple names.')
        source=canonical_path(path)
        if dest==source or source in dest.parents or dest in source.parents:raise StewardError('Backup and source paths must be disjoint.')
        if any(source==s or source in s.parents or s in source.parents for s in parsed.values()):raise StewardError('Overlapping snapshot source trees.')
        parsed[label]=source
    if not parsed:raise StewardError('At least one source is required.')
    states={label:tree_state(path) for label,path in parsed.items()}
    required=sum(v['size'] for state in states.values() for v in state.values())
    existing=dest.parent
    while not existing.exists():existing=existing.parent
    if shutil.disk_usage(existing).free<required+64*1024**2:raise StewardError('Insufficient backup space plus reserve.')
    dest.mkdir(parents=True,exist_ok=False)
    receipt={'schema_version':1,'created_at':utc(),'status':'incomplete','sources':{k:str(v) for k,v in parsed.items()},'files':states,'total_bytes':required,'file_count':sum(map(len,states.values()))}
    write_json(dest/'snapshot.json',receipt)
    for label,source in parsed.items():
        shutil.copytree(source,dest/label,symlinks=False)
        if tree_state(dest/label)!=states[label]:raise StewardError('Backup hash verification failed; retain incomplete backup for inspection.')
    if any(tree_state(source)!=states[label] for label,source in parsed.items()):raise StewardError('Source changed during backup; receipt remains incomplete.')
    check_closed(closed_confirmed)
    receipt['status']='verified';write_json(dest/'snapshot.json',receipt)
    return {'status':'verified','receipt':str(dest/'snapshot.json'),'file_count':receipt['file_count'],'total_bytes':required}

def verify_snapshot(destination):
    dest=safe_path(destination);receipt=read_json(dest/'snapshot.json')
    if receipt.get('status')!='verified':raise StewardError('Snapshot was not completed successfully.')
    for label,state in receipt['files'].items():
        if not re.fullmatch(r'[A-Za-z0-9_-]+',label):raise StewardError('Invalid snapshot source label.')
        if tree_state(dest/label)!=state:raise StewardError('Snapshot hash mismatch: '+label)
    return {'status':'verified','receipt':str(dest/'snapshot.json'),'file_count':receipt['file_count']}

def validate_pack(root=ROOT):
    root=Path(root)
    loose=sorted(path.name for path in root.iterdir() if not path.is_dir() and path.name not in {'AGENTS.md','.gitignore'})
    if loose:raise StewardError('Unexpected loose root files: '+', '.join(loose))
    a=read_json(root/'config/addon-plan.json');d=read_json(root/'config/candidate-decisions.json');o=read_json(root/'config/feature-owners.json');p=read_json(root/'config/profiles.json');tests=read_json(root/'config/smoke-tests.json');config=read_json(root/'config/configuration-plan.json')
    ids=[x['key'] for x in a['addons']]
    if len(ids)!=len(set(ids)):raise StewardError('Duplicate addon key.')
    by={x['key']:x for x in a['addons']}; excluded={x['key'] for x in d['excluded']}
    if excluded&set(ids):raise StewardError('An excluded addon is also selected.')
    if len({x['source_url'].casefold() for x in a['addons']})!=len(ids):raise StewardError('Duplicate project source.')
    for selection in ('primary','conditional'):
        keys={x['key'] for x in a['addons'] if x['selection']==selection}
        if keys!={x['key'] for x in d[selection]}:raise StewardError('Candidate decisions disagree with selection.')
        if len(keys)!=a['selection_policy'][selection+'_count']:raise StewardError('Incorrect selection count.')
    if len(excluded)!=a['selection_policy']['excluded_count']:raise StewardError('Incorrect excluded count.')
    for x in a['addons']:
        if x['selection']=='conditional' and not x.get('install_if'):raise StewardError('Conditional gate missing: '+x['key'])
        if not x['source_url'].startswith('https://'):raise StewardError('Publisher source must be HTTPS.')
        for dep in x.get('depends_on',[]):
            if dep not in by or dep==x['key']:raise StewardError('Unresolved/self dependency.')
    visiting=set();visited=set()
    def visit(key):
        if key in visiting:raise StewardError('Dependency cycle.')
        if key in visited:return
        visiting.add(key)
        for dep in by[key].get('depends_on',[]):visit(dep)
        visiting.remove(key);visited.add(key)
    for key in ids:visit(key)
    fids=[x['feature'] for x in o['features']]
    if len(set(fids))!=len(fids):raise StewardError('Competing feature ownership.')
    for x in o['features']:
        if x['owner'] not in by and x['owner']!='existing:emberkeep':raise StewardError('Unknown feature owner.')
    scoped = config.get('character_feature_targets', [])
    if len({target['character'] for target in scoped}) != len(scoped):
        raise StewardError('Duplicate character feature target.')
    for target in scoped:
        owners, fallbacks = target['owners'], target['installed_fallbacks']
        disabled = set(target['disabled_addons'])
        if (not owners.keys() <= set(fids) or not fallbacks.keys() <= owners.keys()
                or not (set(owners.values()) | set(fallbacks.values()) | disabled) <= by.keys()
                or disabled & set(owners.values()) or not set(fallbacks.values()) <= disabled):
            raise StewardError('Character feature target conflicts with addon ownership or disabled state.')
    modeids=[x['key'] for x in p['profiles']]
    if len(set(modeids))!=len(modeids) or p['default'] not in modeids:raise StewardError('Invalid mode IDs/default.')
    if sum(bool(x.get('default')) for x in p['profiles'])!=1:raise StewardError('Exactly one default mode required.')
    for mode in p['profiles']:
        s=mode['settings']
        if s['arrow']!='tomtom' or s['group_frames']!='healbot':raise StewardError('Mode contradicts UI ownership.')
        if any(s.get(k) is not False for k in ('auto_quest_accept','auto_turnin','auto_equip','auto_mail','auto_chat','extra_sparkles')):raise StewardError('Mode enables an unwanted automation.')
    for case in tests['cases']:
        if any(k not in by and k!='existing:emberkeep' for k in case['addons']):raise StewardError('Smoke test references unknown addon.')
    return {'status':'pack_contract_passed','pack_version':a['pack_version'],'primary':a['selection_policy']['primary_count'],'conditional':a['selection_policy']['conditional_count'],'excluded':len(excluded),'feature_owners':len(fids),'modes':len(modeids),'runtime_checks':len(tests['cases']),'desktop_installation':'not_performed_by_this_check'}

def initialize(root=ROOT):
    root=Path(root);validate_pack(root);reports=root/'reports';reports.mkdir(exist_ok=True)
    # Never overwrite the user's existing installation progress on a second launch.
    files={'feature-owners.json':read_json(root/'config/feature-owners.json'),'smoke-tests.json':read_json(root/'config/smoke-tests.json'),'session-state.json':{'schema_version':1,'created_at':utc(),'phase':'discovery','manifest_sha256':digest(root/'config/addon-plan.json'),'desktop_target_verified':False,'completed_steps':[],'blockers':[]},'addon-lock.json':{'schema_version':1,'packages':[],'note':'Populate only from actual resolved/downloaded/installed evidence.'}}
    added=[]
    for name,data in files.items():
        target=reports/name
        if not target.exists():write_json(target,data);added.append(name)
    target=reports/'installation-report.md'
    if not target.exists():shutil.copyfile(root/'templates/installation-report.md',target);added.append(target.name)
    return {'status':'initialized','created':added,'existing_progress':'preserved'}

def readiness(root=ROOT):
    root=Path(root);validate_pack(root);report=root/'reports';missing=[];bad=[]
    for name in ('session-state.json','addon-lock.json','feature-owners.json','smoke-tests.json'):
        if not (report/name).exists():missing.append(name)
    if missing:return {'status':'not_ready','missing':missing}
    state=read_json(report/'session-state.json');lock=read_json(report/'addon-lock.json');owners=read_json(report/'feature-owners.json');checks=read_json(report/'smoke-tests.json');expected=read_json(root/'config/addon-plan.json')
    try:
        from ui_evidence import claim_issues
    except ModuleNotFoundError:
        from tools.ui_evidence import claim_issues
    for issue in claim_issues(root, {"lock": lock, "features": owners, "tests": checks}):
        bad.append(f"Unverified UI promotion: {issue['kind']}:{issue['subject']} ({issue['reason']})")
    if state.get('manifest_sha256')!=digest(root/'config/addon-plan.json'):bad.append('Manifest changed: reconcile progress before resuming.')
    if state.get('desktop_target_verified') is not True:bad.append('Desktop target not verified.')
    if state.get('protected_verification')!='passed':bad.append('Protected project comparison not passed.')
    receipt=state.get('backup_receipt')
    if not receipt:
        bad.append('Verified backup receipt missing.')
    else:
        try:
            if state.get('backup_receipt_kind')=='reviewed_link_preserving':
                # A local agent may use another backup tool for linked development addons.
                # Verify the preserved review receipt; this branch does not independently
                # validate that tool's backup format, and exposes that limit in the result.
                rp=safe_path(receipt)
                if digest(rp)!=state.get('backup_receipt_sha256'):
                    raise StewardError('External backup receipt hash changed.')
                review=read_json(rp)
                if review.get('status')!='verified' or not review.get('hash_verification_evidence') or not review.get('restore_procedure'):
                    raise StewardError('External backup verification evidence missing.')
            else:
                verify_snapshot(Path(receipt).parent)
        except (StewardError,OSError,ValueError,KeyError):
            bad.append('Backup receipt absent, incomplete or no longer verifies.')
    records={x.get('key'):x for x in lock.get('packages',[])}
    for addon in expected['addons']:
        r=records.get(addon['key'],{})
        if r.get('outcome')=='deferred' and r.get('reason'):continue
        if r.get('package_status') not in ('installed','existing','bundled') or r.get('activation_status') not in ('configured','on_demand') or r.get('runtime_status')!='passed':bad.append(addon['key']+': unresolved installation/configuration/runtime evidence')
    targets={x['feature'] for x in read_json(root/'config/feature-owners.json')['features']}
    recorded={x.get('feature'):x for x in owners.get('features',[])}
    for feature in targets:
        r=recorded.get(feature,{})
        if r.get('status')=='deferred' and r.get('reason'):continue
        if r.get('status')!='verified' or not r.get('runtime_evidence'):bad.append(feature+': ownership not verified')
    required={x['id'] for x in read_json(root/'config/smoke-tests.json')['cases']}
    actual={x.get('id'):x for x in checks.get('cases',[])}
    for key in required:
        r=actual.get(key,{})
        if r.get('status')!='passed' or not r.get('evidence'):bad.append(key+': runtime test pending or failed')
    return {'status':'not_ready' if bad else 'recorded_checks_complete','limitations':bad,'backup_verification_kind':state.get('backup_receipt_kind','helper_snapshot'),'note':'This checks completeness of agent-recorded evidence; it does not independently run the game. For reviewed external backups it verifies the review receipt, not the external backup format. Deferred addons remain explicitly excluded from the working subset.'}

def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
    for c in ('validate','init','readiness'):sub.add_parser(c)
    inv=sub.add_parser('inventory');inv.add_argument('--addons',required=True);inv.add_argument('--output')
    audit=sub.add_parser('audit-archive');audit.add_argument('archive');audit.add_argument('--protected-name',action='append',default=[]);audit.add_argument('--max-expanded-gib',type=int,default=None,help='Lower the declared expanded-size cap (size_policy); it cannot be raised')
    snap=sub.add_parser('snapshot');snap.add_argument('--source',action='append',required=True);snap.add_argument('--destination',required=True);snap.add_argument('--closed-confirmed',action='store_true')
    ver=sub.add_parser('verify-snapshot');ver.add_argument('destination')
    args=parser.parse_args()
    try:
        if args.command=='validate':result=validate_pack()
        elif args.command=='init':result=initialize()
        elif args.command=='readiness':result=readiness()
        elif args.command=='inventory':
            result=inventory(args.addons)
            if args.output:write_json(safe_path(args.output),result)
        elif args.command=='audit-archive':result=audit_archive(args.archive,args.protected_name,None if args.max_expanded_gib is None else args.max_expanded_gib*1024**3)
        elif args.command=='snapshot':result=make_snapshot(args.source,args.destination,args.closed_confirmed)
        else:result=verify_snapshot(args.destination)
        print(json.dumps(result,indent=2));return 2 if result.get('status')=='not_ready' else 0
    except (StewardError,OSError,ValueError,KeyError,zipfile.BadZipFile,subprocess.SubprocessError) as e:
        print(json.dumps({'status':'blocked','reason':str(e)}));return 1
if __name__=='__main__':sys.exit(main())
