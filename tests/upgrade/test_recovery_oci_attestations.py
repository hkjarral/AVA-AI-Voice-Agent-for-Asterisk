"""Synthetic three-image containerd/BuildKit layout; no captured host artifacts."""
import copy
import hashlib
import io
import json
import tarfile

import pytest
from scripts.upgrade_recovery.images import ImageArchiveError, validate_image_archive

MANIFEST='application/vnd.oci.image.manifest.v1+json'
INDEX='application/vnd.oci.image.index.v1+json'
CONFIG='application/vnd.oci.image.config.v1+json'
EMPTY='application/vnd.oci.empty.v1+json'
INTOTO='application/vnd.in-toto+json'
ARTIFACT='application/vnd.docker.attestation.manifest.v1+json'


def archive_fixture(tmp_path, change=None):
    blobs={};roots=[];compatibility=[];configs=[];saved=[]
    def put(raw,kind):
        if not isinstance(raw,bytes):raw=json.dumps(raw,sort_keys=True,separators=(',',':')).encode()
        digest='sha256:'+hashlib.sha256(raw).hexdigest()
        blobs['blobs/sha256/'+digest[7:]]=raw
        return dict(mediaType=kind,digest=digest,size=len(raw))
    empty=put(b'{}',EMPTY)
    for number in range(3):
        payload=('synthetic image layer '+str(number)).encode()
        image_layer=put(payload,'application/vnd.oci.image.layer.v1.tar')
        if change=='artifact_layer_as_image' and number==1:
            image_layer=dict(saved[0]['layer'],mediaType='application/vnd.oci.image.layer.v1.tar')
        if change=='data_image_layer' and number==0:image_layer['data']='e30='
        config=put(dict(architecture='amd64',os='linux',config=dict(Env=['SYNTHETIC_IMAGE='+str(number)]),
            rootfs=dict(type='layers',diff_ids=[image_layer['digest']])),CONFIG)
        configs.append(config['digest'])
        if change=='data_image_config' and number==0:config['data']='e30='
        normal=put(dict(schemaVersion=2,mediaType=MANIFEST,config=config,layers=[image_layer]),MANIFEST)
        normal['platform']=dict(architecture='amd64',os='linux')
        if change=='data_image_manifest' and number==0:normal['data']='e30='
        statement=dict(_type='https://in-toto.io/Statement/v1',subject=[dict(name='synthetic',digest=dict(sha256=normal['digest'][7:]))],
            predicateType='https://slsa.dev/provenance/v1',predicate={})
        layer=put(statement,INTOTO);layer['annotations']={'in-toto.io/predicate-type':'https://slsa.dev/provenance/v1'}
        doc=dict(schemaVersion=2,mediaType=MANIFEST,artifactType=ARTIFACT,subject={k:v for k,v in normal.items() if k!='platform'},
            config=copy.deepcopy(empty),layers=[layer])
        if change=='inline_data':doc['config']['data']='e30='
        annotations={'vnd.docker.reference.type':'attestation-manifest','vnd.docker.reference.digest':normal['digest']}
        platform=dict(architecture='unknown',os='unknown')
        children=[normal]
        if number==0:
            if change=='outside_index':annotations['vnd.docker.reference.digest']='sha256:'+'f'*64
            elif change=='platform':platform['os']='linux'
            elif change=='layer_type':doc['layers'][0]['mediaType']='application/octet-stream'
            elif change=='config':doc['config']['mediaType']=CONFIG
            elif change=='empty_bytes':doc['config']=put(b'{ }',EMPTY)
            elif change=='subject':doc['subject']['digest']='sha256:'+'f'*64
            elif change=='subject_size':doc['subject']['size']+=1
            elif change=='no_sibling':children=[]
            elif change=='zero_layers':doc['layers']=[]
            elif change=='nine_layers':doc['layers']=[copy.deepcopy(layer) for _ in range(9)]
            elif change in ('oversize','limit'):
                size=1024*1024+(1 if change=='oversize' else 0)
                doc['layers']=[put(b'{}'+b' '*(size-2),INTOTO)]
            elif change=='config_extra':doc['config'].update(data='e30=',extra=True)
            elif change in ('data_no_padding','data_json','data_null','data_number','data_mapping'):
                doc['config']['data']={'data_no_padding':'e30','data_json':'{}','data_null':None,'data_number':123,'data_mapping':{}}[change]
            elif change=='data_subject':doc['subject']['data']='e30='
            elif change=='data_attestation_layer':doc['layers'][0]['data']='e30='
            elif change=='bad_annotation':annotations['vnd.docker.reference.type']='other-artifact'
            elif change=='urls_layer':doc['layers'][0]['urls']=[]
            elif change=='urls_subject':doc['subject']['urls']=['https://synthetic.invalid/never-fetch']
            elif change=='sibling_index':
                nested=put(dict(schemaVersion=2,mediaType=INDEX,manifests=[normal]),INDEX)
                children=[nested];doc['subject']=nested;annotations['vnd.docker.reference.digest']=nested['digest']
        att=put(doc,MANIFEST);att['annotations']=annotations;att['platform']=platform
        if number==0 and change=='urls_attestation':att['urls']=[]
        if number==0 and change=='data_attestation_manifest':att['data']='e30='
        children.append(att)
        if number==0 and change=='two_attestations':
            second=put(dict(doc,annotations={'synthetic':'second'}),MANIFEST)
            children.append(dict(second,annotations=annotations,platform=platform))
        if number==1 and change in ('cached_outside_index','cached_platform','reuse','cached_manifest_role'):
            previous=saved[0]
            reused=copy.deepcopy(previous['attestation'])
            if change=='cached_platform':
                children.insert(0,previous['normal']);reused['platform']['os']='linux'
            elif change=='reuse':children.insert(0,previous['normal'])
            elif change=='cached_manifest_role':reused.pop('annotations');reused.pop('platform')
            children.append(reused)
        index=put(dict(schemaVersion=2,mediaType=INDEX,manifests=list(reversed(children)) if change=='reverse' else children),INDEX)
        if number==0 and change=='data_index':index['data']='e30='
        roots.append(index)
        saved.append(dict(normal=normal,attestation=att,layer=layer,index=index))
        compatibility.append(dict(Config='blobs/sha256/'+config['digest'][7:],RepoTags=None,
            Layers=['blobs/sha256/'+image_layer['digest'][7:]]))
    if change=='root_attestation':roots[0]=saved[0]['attestation']
    if change=='corrupt_blob':blobs['blobs/sha256/'+saved[0]['layer']['digest'][7:]]=b'synthetic corrupt bytes'
    if change=='artifact_compat_config':compatibility[0]['Config']='blobs/sha256/'+empty['digest'][7:]
    blobs.update({'manifest.json':json.dumps(compatibility).encode(),'index.json':json.dumps(dict(schemaVersion=2,manifests=roots)).encode(),
        'oci-layout':b'{"imageLayoutVersion":"1.0.0"}'})
    path=tmp_path/'synthetic-three-images.tar'
    with tarfile.open(str(path),'w') as archive:
        for name,raw in blobs.items():
            member=tarfile.TarInfo(name);member.size=len(raw);archive.addfile(member,io.BytesIO(raw))
    return path,[root['digest'] for root in roots],configs,empty['digest']


@pytest.mark.parametrize('shape',[None,'reverse','reuse','limit','inline_data'])
def test_three_content_only_images_with_same_index_attestations_are_admitted(tmp_path,shape):
    path,ids,configs,empty=archive_fixture(tmp_path,shape)
    facts=validate_image_archive(path,ids)
    assert facts['format']=='oci' and facts['image_ids']==sorted(ids)
    assert facts['config_ids']==sorted(configs) and empty not in facts['config_ids']
    assert facts['untagged'] is True


@pytest.mark.parametrize('change',[
    'outside_index','platform','layer_type','config','empty_bytes','subject','subject_size','no_sibling',
    'two_attestations','corrupt_blob','zero_layers','nine_layers','oversize','config_extra','bad_annotation',
    'urls_layer','urls_subject','urls_attestation','sibling_index','root_attestation',
    'data_no_padding','data_json','data_null','data_number','data_mapping',
    'data_image_layer','data_image_config','data_image_manifest','data_subject','data_attestation_layer',
    'data_attestation_manifest','data_index',
    'cached_outside_index','cached_platform','cached_manifest_role','artifact_layer_as_image','artifact_compat_config',
])
def test_unproven_artifact_shapes_and_cached_context_changes_are_refused(tmp_path,change):
    path,ids,_,_=archive_fixture(tmp_path,change)
    with pytest.raises(ImageArchiveError):validate_image_archive(path,ids)
