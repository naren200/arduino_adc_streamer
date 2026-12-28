"""Strict V2 electrical sources with method-local calibration state."""
from __future__ import annotations
import copy
import json
from pathlib import Path
from . import array_labels as arrays, force_export as fx, force_evidence as evidence
from .force_method import fingerprint
from pzt_force_engine.boards.testboard_7953.v2 import sensor_params as sp, RouteForceModel


def electrical_content(document):
    """The parts of a V2 source that decide the calculation.

    The latest file is rewritten after every fit, so its save times, per-route
    history and the calibration state stored beside it do not count.
    """
    from . import v2_io
    if document.get('format') != v2_io.LATEST_FORMAT:
        return {k: v for k, v in document.items() if k not in ('force_state', 'content_sha256')}
    content = {k: document.get(k) for k in ('format', 'board_type', 'board_instance', 'origin', 'voltage_span_v',
                                            'layout_hash', 'model_revision_family', 'mapping')}
    content['routes'] = {key: {name: holder['current'] for name, holder in branch['routes'].items()}
                         for key, branch in document['branches'].items() if branch['routes']}
    return content


class V2ForceInputs(fx.ForceInputs):
    method = 'V2'

    def same_electrical(self, path):
        """Whether the file on disk would calculate the same as this loaded source."""
        current = json.loads(Path(path).read_text(encoding='utf-8'))
        return electrical_content(current) == electrical_content(self.document)

    @classmethod
    def load(cls, path, group_map, settings, *, board_instance, simulated=False, v1=None):
        from . import v2_io, v2_metadata
        path = Path(path)
        document = json.loads(path.read_text(encoding='utf-8'))
        arrays.reject_obsolete_tree(document, path.name, error=fx.ForceExportError)
        fmt = document.get('format')
        if fmt not in (sp.FORMAT, v2_io.LATEST_FORMAT):
            raise fx.ForceExportError('Select V2 parameters or V2 latest measurements for method V2')
        board_type=document.get('board',{}).get('board_type') if fmt==sp.FORMAT else document.get('board_type')
        if board_type not in sp.BOARD_TYPES:raise fx.ForceExportError('V2 source is for another board type')
        from pzt_force_engine.boards.testboard_7953.v2 import MODEL_REVISION
        family=document.get('model_revision') if fmt==sp.FORMAT else document.get('model_revision_family')
        if family!=MODEL_REVISION:raise fx.ForceExportError('Obsolete V2 model revision; repeat the measurement')
        expected = dict(board_instance=board_instance, origin='simulated' if simulated else 'hardware',
                        layout_hash=group_map.layout_hash, voltage_span_v=settings.vref,
                        mapping=v2_metadata.context()[1])
        for field, value in expected.items():
            actual = document.get('board',{}).get(field) if field=='board_instance' and fmt==sp.FORMAT else document.get(field)
            if actual != value:
                raise fx.ForceExportError('V2 source %s differs from the current board/settings' % field)
        self = cls(fx.ForceInputs.new(group_map, settings, board_instance=board_instance,
                                     simulated=simulated).data)
        self.data['charge_conversion_model']='testboard7953-v2-force-1'
        self.document = document
        self._load_options=dict(group_map=group_map,settings=copy.deepcopy(settings),board_instance=board_instance,simulated=simulated,v1=v1)
        self.source_path = path
        self._entries = {}
        self._models = {}
        self._reasons = {}
        self._source_labels = arrays.labels(document.get('array_labels'))
        if fmt == sp.FORMAT:
            parsed = sp.parse_v2_params(document)
            self._entries = document['routes']
        else:
            routes = {}
            for connector, label in self.data['array_labels'].items():
                branch = document['branches'].get('%s/%s' % (connector,label), {})
                for key, holder in branch.get('routes',{}).items():
                    current = holder['current']
                    if current.get('availability') == 'usable':
                        routes[key] = current['record']
                    else:
                        self._reasons[key] = current.get('reason','latest fit failed')
            self._entries = routes
            root = sp.build_v2_params_record(routes, board_instance=board_instance,
                voltage_span_v=settings.vref, array_labels=settings.array_labels,
                origin=expected['origin'], layout_hash=expected['layout_hash'], mapping=expected['mapping'])
            from types import SimpleNamespace
            parsed = sp.parse_v2_params(root) if routes else SimpleNamespace(routes=[])
        for row in parsed.routes:
            key = row.route
            try:
                if row.status != 'ACCEPTED':
                    raise ValueError('fit status '+row.status)
                arrays.check_entry(self._entries[key],self.data['array_labels'],arrays.connector_for_adc(row.adc))
                electrical=row.electrical
                entry=self._entries[key]
                if 'r_l_assumed_ohm' in entry:
                    from dataclasses import replace
                    from .v2_rl_fit import validated_default
                    fitted=validated_default(entry,electrical)
                    electrical=replace(electrical,r_l_ohm=fitted['r_l_ohm'] if fitted else entry['r_l_assumed_ohm'])
                model = RouteForceModel((row.adc,row.input), electrical,
                    row.metadata['v_fit_range_v'],row.t_l_range_s,row.t_m_range_s,settings.vref)
                model.validate_span()
                self._models[(row.adc,row.input)] = model
            except ValueError as exc:
                self._reasons[key] = str(exc)
        saved = document.get('force_state',{}).get('branches',{})
        for connector,label in self.data['array_labels'].items():
            branch=saved.get('%s/%s'%(connector,label),{})
            for name,entries in branch.get('force_inputs',{}).items():
                self.data['force_inputs'].setdefault(name,{}).update(copy.deepcopy(entries))
            self.data.setdefault('sensor_params_state',{}).update(copy.deepcopy(branch.get('sensor_params_state',{})))
        for gid in self.group_ids:
            if gid not in self.data['force_inputs'].get('relative_polarity',{}):
                if v1 is not None:
                    self.set_relative_polarity(gid,v1.relative_polarity(gid))
                else:
                    self.data.setdefault('polarity_warnings',{})[gid]='V2 polarity defaults to +1; confirm with a press check'
        self._refresh()
        return self

    def activate_labels(self,value):
        value=arrays.labels(value)
        if value==self.data['array_labels']:return
        self.save(self.source_path)
        options={**self._load_options,'settings':copy.deepcopy(self._load_options['settings'])}
        options['settings'].array_labels=value
        replacement=self.load(self.source_path,**options)
        selection=getattr(self,'source_selection','loaded file')
        self.__dict__.update(replacement.__dict__)
        self.source_selection=selection

    def quality_issues(self,gid):
        group=self.data['mapping']['groups'].get(gid)
        if group is None:return ['select an Array and PZT package']
        c=group['array'];label=self.data['array_labels'][str(c)]
        if label is None:return ['connector %d is not connected'%c]
        issues=[]
        if self.document['format']==sp.FORMAT and self._source_labels[str(c)]!=label:
            issues.append('fitted on array %s, connector %d now has %s'%(self._source_labels[str(c)],c,label))
        for route in group['routes']:
            ref=(route['adc'],route['input']);key='%d:%d'%ref
            if ref not in self._models:issues.append('%s: %s'%(key,self._reasons.get(key,'no ACCEPTED current fit')))
            elif self._entries[key].get('array_label')!=label:
                issues.append('%s: fitted array label differs'%key)
        return issues

    def route_models(self,gid,v_span=None):
        issues=self.quality_issues(gid)
        if issues:raise fx.ForceExportError('; '.join(issues))
        return {(r['adc'],r['input']):self._models[(r['adc'],r['input'])]
                for r in self.data['mapping']['groups'][gid]['routes']}

    def latest(self,gid):
        if gid not in self.group_ids:return None
        rows=[]
        for route in self.data['mapping']['groups'][gid]['routes']:
            ref=(route['adc'],route['input']);key='%d:%d'%ref;entry=self._entries.get(key)
            if entry:
                period=entry.get('acquired_at_range') or [None,None]
                rows.append(dict(ref=list(ref),position=route['position'],status='usable' if ref in self._models else 'failed',
                                 measured_at=period[1],measurement_started_at=period[0],record=copy.deepcopy(entry)))
        if not rows:return None
        starts=[r['measurement_started_at'] for r in rows if r['measurement_started_at']]
        ends=[r['measured_at'] for r in rows if r['measured_at']]
        return dict(routes=rows,status=self.status(gid),revision=self.package_fingerprint(gid),
                    measured_at=max(ends) if ends else None,measurement_started_at=min(starts) if starts else None)

    def status(self,gid):return fx.FAILED if self.quality_issues(gid) else fx.COMPLETE
    def model_provenance(self,gid):return 'measured'
    def off_state(self,gid):return {}
    def off_leakage_pc_per_s(self,gid):return 0.
    def set_off_leakage_pc_per_s(self,gid,value):
        if value:raise fx.ForceExportError('V2 leakage uses R_l; V1 off-state controls do not apply')

    def package_fingerprint(self,gid):
        group=self.data['mapping']['groups'][gid]
        rows={}
        for r in group['routes']:
            ref=(r['adc'],r['input']);key='%d:%d'%ref
            row=self._entries.get(key,{})
            # R_l display identification does not refit capacitance or package d33.
            # The force backend still hashes the effective R_l and invalidates drift.
            rows[key]={k:v for k,v in row.items() if k not in sp.ROUTE_METADATA and
                k not in ('connector','array_label','r_l_assumed_ohm','r_l_origin','r_l_se_ohm',
                          'r_l_lag_l_range_us','r_l_fit_status','r_l_fit')}
            if 'r_l_assumed_ohm' in row:rows[key]['r_l_ohm']=row['r_l_assumed_ohm']
        return fingerprint(dict(method='V2',group=group,routes=rows,
            identity=arrays.entry_identity(self.data['array_labels'],group['array']),
            board=self.data['provenance'],model=self.document.get('model_revision',self.document.get('model_revision_family'))))

    def electrical_hash(self,gid=None):
        return self.package_fingerprint(gid) if gid else fingerprint({g:self.package_fingerprint(g) for g in self.group_ids})

    def _refresh(self):
        # State validation is method-independent; V1 route coefficient checks are not.
        for gid,entry in self.data['force_inputs']['d33_eff_c_per_n'].items():
            if entry.get('electrical_manifest_sha256')!=self.electrical_hash(gid) or entry.get('relative_polarity')!=self.relative_polarity(gid):
                entry['status']='stale'
        self.data['updated']=fx._now()

    def summary_text(self):
        return '%d of %d V2 packages ACCEPTED'%(len(self.ready_groups()),len(self.group_ids))

    def set_d33_eff(self,gid,value,provenance):
        super().set_d33_eff(gid,value,provenance)
        self.data['force_inputs']['d33_eff_c_per_n'][gid]['charge_conversion_model']=self.data['charge_conversion_model']

    def _body(self):
        return copy.deepcopy(self.document)

    def save(self,path):
        if Path(path).resolve()!=self.source_path.resolve():
            raise fx.ForceExportError('V2 calibration state must stay with its selected electrical source')
        current=json.loads(Path(path).read_text(encoding='utf-8'))
        if electrical_content(current)!=electrical_content(self.document):
            raise fx.ForceExportError('V2 electrical source changed on disk; reload before saving calibration state')
        document=copy.deepcopy(current)
        branches=document.setdefault('force_state',{}).setdefault('branches',{})
        for connector,label in self.data['array_labels'].items():
            if label is None:continue
            gids={g for g in self.group_ids if self.data['mapping']['groups'][g]['array']==int(connector)}
            branches['%s/%s'%(connector,label)]={
                'force_inputs':{name:{g:copy.deepcopy(row) for g,row in entries.items() if g in gids}
                    for name,entries in self.data['force_inputs'].items() if isinstance(entries,dict)},
                'sensor_params_state':{g:copy.deepcopy(row) for g,row in self.data.get('sensor_params_state',{}).items() if g in gids}}
        evidence.write_json(path,document)
        self.document=document
        return Path(path)
