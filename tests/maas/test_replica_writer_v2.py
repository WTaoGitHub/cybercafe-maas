from copy import deepcopy
import asyncio
from dataclasses import replace
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from maas_platform.replica_observe import native_devices, run
from maas_platform.replica_reconcile import ReconcileObserve
from maas_platform.replica_writer_v2 import ReconcileWriter
from maas_platform.replica_control import control, targets
from maas_replica_execution import PendingWrite
from maas_replica_apply import LocalManagement
from maas_replica_pressure import PressureGate
from test_replica_reconcile import model, worker, policy
from test_replica_contract import config
from maas_platform.replica_contract import ControlPolicy
from maas_platform.replica_apply import model_settings
from maas_replica_native import NativeAdapter


def use_231(fixture):
    fixture.version = 'v2.3.1'
    for row in fixture.rows['models'].values():
        row.update(disaggregation=None, gather=None, roles=None, gpu_type_selector=None,
                   native_anthropic_api=True, revision_history_limit=8, scaling_schedule=None,
                   state='running', state_message='', role_status=None, stale=False,
                   degradations=None, restarting_since=None, deleted_at=None)


class WriterV2Test(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name); self.now = 100
        self.policy = policy('apply', stability=0)
        self.refresh_value = self.policy
        self.rows = {'workers': {4: worker()}, 'models': {1: model()}, 'model-instances': {}}
        self.sample = self.root/'pressure.json'
        self.gate = PressureGate(self.sample, clock=lambda: self.now)
        self.observer = ReconcileObserve(native_devices, self.gate, state_directory=self.root/'state',
                                         clock=lambda: self.now, wall_clock=lambda: self.now)
        self.state = self.observer.state
        self.state.adopt(self.policy, self.rows['models'], expected_targets={1: 0})
        self.journal = PendingWrite(self.root/'write.json')
        self.writes = []; self.outcome = 'success'; self.invalidate_on_get = False
        self.pause_on_refresh = False; self.version = 'v2.2.3'
        self.writer = self.make_writer()

    def make_writer(self):
        return ReconcileWriter(1, {1: 2}, self.journal, self.state, self.request,
                               pressure=PressureGate(self.sample, clock=lambda: self.now),
                               clock=lambda: self.now, wall_clock=lambda: self.now)

    async def listing(self, client, kind):
        return deepcopy(self.rows[kind])

    async def request(self, method, path, body=None):
        if path == '/version':
            return {'version': self.version}
        if path.split('?')[0] in ('/v2/workers', '/v2/models', '/v2/model-instances'):
            key = path.split('?')[0].split('/')[-1]
            values = list(self.rows[key].values())
            return {'items': deepcopy(values), 'pagination': {'page': 1, 'totalPage': 1, 'total': len(values)}}
        self.assertTrue(path.startswith('/v2/models/'))
        model_id = int(path.rsplit('/', 1)[-1])
        row = self.rows['models'][model_id]
        if method == 'GET':
            if self.invalidate_on_get:
                self.refresh_value = policy('apply', stability=0)
            return deepcopy(row)
        self.assertEqual(method, 'PUT'); self.assertIsNotNone(self.journal.read())
        self.writes.append(deepcopy(body))
        if self.outcome == 'before_commit_timeout':
            raise TimeoutError()
        before = row['replicas']
        row['replicas'] = body['replicas']
        if row['replicas'] < before:
            rows = self.rows['model-instances']
            if self.outcome != 'defer_scale_down':
                for ident in sorted(rows, reverse=True):
                    if rows[ident]['model_id'] == model_id:
                        removed = rows.pop(ident)
                        if removed.get('worker_id') in self.rows['workers']:
                            memory = self.rows['workers'][removed['worker_id']]['status']['gpu_devices'][0]['memory']
                            amount = (removed.get('computed_resource_claim') or {}).get('vram', {}).get('0', 4)
                            memory['allocated'] = max(0, memory['allocated'] - amount)
                        break
                row['ready_replicas'] = sum(r['model_id'] == model_id and r['state'] == 'running' for r in rows.values())
            if self.outcome == 'after_commit_timeout':
                raise TimeoutError()
            return
        if self.outcome == 'native_filled_fields':
            row.update(categories=['llm'], distributable=False)
        ident = len(self.rows['model-instances']) + 1
        self.rows['model-instances'][ident] = dict(id=ident, model_id=model_id, worker_id=None,
                                                  gpu_indexes=None, state='pending')
        if self.outcome == 'after_commit_timeout':
            raise TimeoutError()

    async def advance(self):
        await self.observer.tick(None, self.listing, self.policy, subscribed=False,
                                  pending_journal=self.journal)
        def refresh():
            if self.pause_on_refresh:
                self.state.pause()
            return self.refresh_value
        return await self.writer.reconcile(self.policy, self.observer, refresh=refresh)

    def running(self):
        self.rows['models'][1]['ready_replicas'] = 1
        self.rows['model-instances'][1].update(state='running', worker_id=4, gpu_indexes=[0])
        self.rows['model-instances'][1]['computed_resource_claim'] = {'vram': {'0': 4}}
        self.rows['workers'][4]['status']['gpu_devices'][0]['memory']['allocated'] = 4

    def parallel(self, *, maximum=4, limit=2, pressure_mode='disabled'):
        raw = config(mode='apply', pressure_mode=pressure_mode)
        raw['models']['1']['max_replicas'] = maximum
        raw['execution'].update(max_inflight_global=limit, max_inflight_per_cluster=limit)
        raw['reconcile']['stability_s'] = 0
        raw['startup'] = {'parallel_startup': True}
        if pressure_mode != 'disabled':
            raw['pressure']['recovery_hold_s'] = 0
        self.policy = ControlPolicy(raw, allow_apply=True); self.refresh_value = self.policy
        self.writer.model_caps[1] = maximum
        self.state.adopt(self.policy, {1: self.rows['models'][1]}, expected_targets={1: 0})

    def assign(self, ident, worker_id):
        self.rows['model-instances'][ident].update(
            state='starting', worker_id=worker_id, gpu_indexes=[0])

    def configure_parked_error(self, parallel=False):
        self.rows['models'] = {1: {**model(), 'replicas': 1, 'restart_on_error': False},
                               2: {**model(), 'id': 2}}
        self.rows['model-instances'] = {377: dict(id=377, model_id=1, state='error',
            worker_id=4, gpu_indexes=[0], computed_resource_claim={'vram': {'0': 4}})}
        raw = config(mode='apply')
        raw['models']['2'] = dict(raw['models']['1'])
        raw['startup'] = {'parallel_startup': parallel}
        raw['reconcile']['stability_s'] = 0
        self.policy = self.refresh_value = ControlPolicy(raw, allow_apply=True)
        self.writer.model_caps = {1: 2, 2: 2}
        self.state.adopt(self.policy, self.rows['models'], expected_targets={1: 1, 2: 0})

    async def test_inactive_instance_charges_only_actual_vram_and_no_startup_slot(self):
        for parallel in (False, True):
            for state in ('error', 'unreachable'):
                with self.subTest(parallel=parallel, state=state):
                    self.configure_parked_error(parallel)
                    self.rows['model-instances'][377]['state'] = state
                    self.rows['workers'] = {4: worker(4)}
                    self.rows['workers'][4]['status']['gpu_devices'][0]['memory']['total'] = (1 << 30) + 4
                    self.assertEqual(await self.advance(), 'pending_hold')
                    self.assertEqual(self.observer.view['plan']['cluster_inflight'], 0)
                    self.rows['workers'][5] = worker(5)
                    self.assertEqual(await self.advance(), 'confirmed')
                    self.assertEqual(self.rows['models'][2]['replicas'], 1)
                    self.assertEqual(await self.advance(), 'idle')
                    self.assertEqual(self.observer.view['plan']['cluster_inflight'], 1)

    async def test_error_recovery_at_final_read_invalidates_exemption(self):
        self.configure_parked_error()
        self.rows['workers'][5] = worker(5)
        await self.observer.tick(None, self.listing, self.policy, subscribed=False)
        self.assertEqual(self.observer.view['plan']['startup_order'], [2])
        self.rows['model-instances'][377]['state'] = 'starting'
        self.assertEqual(await self.writer.reconcile(self.policy, self.observer, refresh=lambda: self.policy),
                         'native_snapshot_changed')
        self.assertEqual(await self.advance(), 'idle')
        self.rows['model-instances'][377]['state'] = 'running'
        self.rows['models'][1]['ready_replicas'] = 1
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(self.observer.view['plan']['inactive_instance_ids'], {})

    async def test_other_start_in_failed_deployment_and_unknown_write_keep_their_guards(self):
        self.configure_parked_error()
        self.rows['workers'][5] = worker(5)
        self.rows['models'][1]['replicas'] = 2
        self.rows['model-instances'][378] = dict(id=378, model_id=1, state='starting',
                                                worker_id=4, gpu_indexes=[0])
        self.assertEqual(await self.advance(), 'idle')
        self.assertEqual(self.observer.view['plan']['cluster_inflight'], 1)
        self.rows['model-instances'][378]['state'] = 'running'
        self.rows['models'][1]['ready_replicas'] = 1
        self.outcome = 'before_commit_timeout'
        self.assertEqual(await self.advance(), 'unresolved')
        self.assertEqual(await self.advance(), 'unresolved')
        self.assertEqual(len(self.writes), 1)
        self.assertIsNotNone(self.journal.read())

    async def test_parallel_starts_second_card_before_first_is_running_despite_allocation_lag(self):
        self.parallel(); self.rows['workers'][5] = worker(5)
        self.assertEqual(await self.advance(), 'confirmed')
        self.assign(1, 4)
        self.assertEqual(await self.advance(), 'confirmed')
        self.assign(2, 5)
        self.assertEqual(await self.advance(), 'idle')
        self.assertEqual([row['replicas'] for row in self.writes], [1, 2])
        self.assertEqual(self.writer.execution_profile, 'parallel_reserved')
        self.assertEqual(self.writer.effective_startup_limit, 2)
        self.assertEqual(self.rows['models'][1]['ready_replicas'], 0)
        # The safety proof withholds whole pending cards even while native
        # allocated telemetry still says zero, rather than fitting four.
        self.assertEqual(self.observer.view['plan']['policy_target'], {1: 2})

    async def test_parallel_caps_one_two_and_four_bound_actual_startup_count(self):
        for limit in (1, 2, 4):
            with self.subTest(limit=limit):
                self.rows = {'workers': {i: worker(i) for i in (4, 5, 6, 7)},
                             'models': {1: model()}, 'model-instances': {}}
                self.writes.clear(); self.parallel(maximum=8, limit=limit)
                for ident in range(1, limit + 1):
                    self.assertEqual(await self.advance(), 'confirmed')
                    self.assign(ident, ident + 3)
                self.assertEqual(await self.advance(), 'idle')
                self.assertEqual(len(self.writes), limit)

    async def test_unassigned_absent_surplus_and_distributed_pending_never_release_extra_slot(self):
        self.parallel(); self.rows['workers'][5] = worker(5)
        self.assertEqual(await self.advance(), 'confirmed')
        original = deepcopy(self.rows['model-instances'])
        changes = ({}, None, {'worker_id': 99, 'gpu_indexes': [0]},
                   {'worker_id': 4, 'gpu_indexes': [0], 'distributed_servers': {'workers': [5]}},
                   {'worker_id': 4, 'gpu_indexes': [0], 'deleted_at': 'now'})
        for change in changes:
            self.rows['model-instances'] = deepcopy(original)
            if change is None:
                self.rows['model-instances'].clear()
            else:
                self.rows['model-instances'][1].update(change)
            self.assertEqual(await self.advance(), 'idle')
            self.assertFalse(self.observer.view['plan']['parallel_safe'])
        self.assign(1, 4)
        self.rows['model-instances'][2] = {**self.rows['model-instances'][1], 'id': 2}
        self.assertEqual(await self.advance(), 'idle')
        self.assertEqual(len(self.writes), 1)

    async def test_unmanaged_pending_in_same_cluster_is_reserved_too(self):
        self.parallel(); self.rows['workers'][5] = worker(5)
        self.rows['models'][2] = {**model(), 'id': 2, 'replicas': 1}
        self.rows['model-instances'][10] = dict(
            id=10, model_id=2, worker_id=None, gpu_indexes=[], state='pending')
        self.assertEqual(await self.advance(), 'idle')
        self.assign(10, 4)
        self.assertEqual(await self.advance(), 'confirmed')
        # One unmanaged and one new managed start exhaust the cluster limit.
        self.assign(2, 5)
        self.assertEqual(await self.advance(), 'idle')
        self.assertEqual(len(self.writes), 1)

    async def test_new_unmanaged_work_after_planning_invalidates_final_full_snapshot(self):
        self.parallel(); self.rows['workers'][5] = worker(5)
        await self.observer.tick(None, self.listing, self.policy, subscribed=False)
        self.rows['models'][2] = {**model(), 'id': 2, 'replicas': 1}
        self.rows['model-instances'][2] = dict(
            id=2, model_id=2, worker_id=5, gpu_indexes=[0], state='starting')
        self.assertEqual(await self.writer.reconcile(self.policy, self.observer,
                                                    refresh=lambda: self.policy), 'native_snapshot_changed')
        self.assertEqual(self.writes, [])

    async def test_blocked_startup_in_one_model_leaves_another_models_reserved_budget_available(self):
        self.rows['workers'][5] = worker(5)
        self.rows['models'][1]['replicas'] = 1
        self.rows['models'][2] = {**model(), 'id': 2}
        self.rows['model-instances'][1] = dict(
            id=1, model_id=1, worker_id=4, gpu_indexes=[0], state='downloading')
        raw = config(mode='apply')
        raw['models'] = {'1': {'vram_claim_bytes': 4, 'max_replicas': 2, 'min_replicas': 1},
                         '2': {'vram_claim_bytes': 4, 'max_replicas': 2, 'min_replicas': 1}}
        raw['startup'] = {'parallel_startup': True}; raw['reconcile']['stability_s'] = 0
        self.policy = ControlPolicy(raw, allow_apply=True); self.refresh_value = self.policy
        self.writer.model_caps = {1: 2, 2: 2}
        self.state.adopt(self.policy, self.rows['models'], expected_targets={1: 1, 2: 0})
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(self.rows['models'][1]['replicas'], 1)
        self.assertEqual(self.rows['models'][2]['replicas'], 1)
        self.assertEqual(len(self.writes), 1)

    async def test_other_cluster_startup_consumes_global_but_not_local_budget(self):
        self.rows['models'][2] = {**model(), 'id': 2, 'cluster_id': 2, 'replicas': 1}
        self.rows['model-instances'][10] = dict(
            id=10, model_id=2, worker_id=None, gpu_indexes=[], state='pending')
        self.parallel(limit=1)
        self.assertEqual(await self.advance(), 'idle')
        self.assertEqual(self.writes, [])
        self.parallel(limit=2)
        self.assertEqual(await self.advance(), 'confirmed')

    async def test_parallel_advisory_degrades_to_one_slot(self):
        self.parallel(pressure_mode='advisory'); self.rows['workers'][5] = worker(5)
        self.assertEqual(await self.advance(), 'pressure_unknown_grace')
        self.now += 31
        self.assertEqual(await self.advance(), 'confirmed')
        self.assign(1, 4); self.now += 61
        # The planner can see the free second card but the degraded writer cap
        # still prevents it from overlapping the first startup.
        self.assertEqual(await self.advance(), 'startup_budget_exhausted')
        self.assertEqual(self.writer.effective_startup_limit, 1)
        self.assertEqual(len(self.writes), 1)

    async def test_high_pressure_blocks_otherwise_feasible_parallel_start(self):
        self.parallel(pressure_mode='advisory'); self.rows['workers'][5] = worker(5)
        self.sample.write_text(json.dumps({'observed_at': self.now, 'worker_ids': [4, 5],
                                          'signals': {'network_rx_mib_s': 200}})); self.sample.chmod(0o600)
        self.assertEqual(await self.advance(), 'pressure_high')
        self.assertEqual(self.writes, [])

    async def test_native_default_distributed_object_without_subordinates_is_single_card(self):
        self.parallel()
        self.rows['models'][1].update(replicas=1, ready_replicas=1)
        self.rows['model-instances'][1] = dict(
            id=1, model_id=1, worker_id=4, gpu_indexes=[0], state='running',
            distributed_servers={'mode': 'delegated', 'download_model_files': True,
                                 'subordinate_workers': None})
        self.rows['workers'][4]['status']['gpu_devices'][0]['memory']['allocated'] = 4
        self.state.adopt(self.policy, self.rows['models'], expected_targets={1: 1})
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertTrue(self.observer.view['plan']['parallel_safe'])
        self.assertEqual(self.rows['models'][1]['replicas'], 2)

    async def test_231_adopt_and_grow_preserve_settings_and_ignore_server_status(self):
        self.parallel()
        use_231(self)
        self.state.path.unlink()
        await control('adopt', self.writer, self.policy, {1: 0}, refresh=lambda: self.policy)
        self.assertEqual(await self.advance(), 'confirmed')
        self.running()
        self.rows['model-instances'][1]['distributed_servers'] = dict(
            mode='delegated', download_model_files=True, subordinate_workers=None,
            orchestration_mode='legacy', workloads=None, stop_requested=False,
            legacy_stop=None, group_recovery=None)
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertTrue(self.observer.view['plan']['parallel_safe'])
        self.assertEqual([body['replicas'] for body in self.writes], [1, 2])
        for body in self.writes:
            self.assertEqual(body['revision_history_limit'], 8)
            self.assertTrue(body['native_anthropic_api'])
            self.assertFalse({'ready_replicas', 'state', 'stale', 'role_status', 'deleted_at'} & body.keys())

    async def test_231_rejects_mismatched_schema_and_unknown_fields_before_writing(self):
        self.version = 'v2.3.1'
        with self.assertRaisesRegex(ValueError, 'schema'):
            await control('adopt', self.writer, self.policy, {1: 0}, refresh=lambda: self.policy)
        with self.assertRaisesRegex(ValueError, 'schema'):
            await self.advance()
        use_231(self)
        row = self.rows['models'][1]
        with self.assertRaisesRegex(ValueError, 'schema'):
            model_settings(dict(row, future_field=True))
        del row['roles']
        with self.assertRaisesRegex(ValueError, 'schema'):
            model_settings(row)
        self.assertEqual(self.writes, [])

    async def test_231_native_schedule_or_roles_only_block_affected_model(self):
        self.add_automatic_deployment()
        use_231(self)
        row = self.rows['models'][1]
        row['scaling_schedule'] = {'enabled': True}
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(self.observer.unsupported, {1: 'native_scaling_schedule'})
        self.assertEqual([w['name'] for w in self.writes], ['second'])
        row['scaling_schedule'] = None
        for field in ('roles', 'disaggregation', 'gather', 'gpu_type_selector', 'restarting_since'):
            row[field] = {'enabled': True}
            await self.advance()
            self.assertIn(1, self.observer.unsupported)
            row[field] = None
        self.assertEqual(len(self.writes), 1)

    async def test_231_uncertain_write_is_recovered_without_resending(self):
        use_231(self)
        self.outcome = 'after_commit_timeout'
        self.assertEqual(await self.advance(), 'unresolved')
        self.writer = self.make_writer()
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(len(self.writes), 1)
        self.assertIsNone(self.journal.read())

    async def test_231_restart_between_snapshot_and_put_stops_dispatch(self):
        use_231(self)
        async def request(method, path, body=None):
            row = await self.request(method, path, body)
            if method == 'GET' and path == '/v2/models/1':
                row['restarting_since'] = '2026-01-01T00:00:00Z'
            return row
        self.writer.request = request
        self.assertEqual(await self.advance(), 'deployment_changed_before_dispatch')
        self.assertFalse(self.writes)
        self.assertIsNone(self.journal.read())

    async def test_231_nonlegacy_or_draining_instances_never_authorize_contraction(self):
        use_231(self)
        self.set_running(3)
        for change in ({'draining_since': 'now'}, {'role': 'prefill'},
                       {'distributed_servers': {'stop_requested': True}},
                       {'distributed_servers': {'workloads': []}},
                       {'distributed_servers': {'orchestration_mode': 'managed'}}):
            self.rows['model-instances'][1].update(change)
            self.assertEqual(await self.advance(), 'idle')
            self.assertEqual(self.observer.unsupported, {1: 'unsupported_instance'})
            for key in change:
                self.rows['model-instances'][1].pop(key)
        self.assertFalse(self.writes)

    async def test_initial_stability_deadline_does_not_wait_full_thirty_second_poll(self):
        self.policy = policy('apply', stability=1)
        self.policy.reconcile = replace(self.policy.reconcile, interval_s=30)
        self.writer.clock = time.monotonic
        queue = asyncio.Queue()
        signals = SimpleNamespace(session=None, changed=asyncio.Event())
        with patch('maas_platform.replica_observe.LOG.info', side_effect=lambda _, p: queue.put_nowait(p)):
            task = asyncio.create_task(run(None, self.listing, signals,
                                           SimpleNamespace(refresh=lambda: self.policy),
                                           writer_factory=lambda _: self.writer))
            try:
                self.assertEqual((await asyncio.wait_for(queue.get(), 4))['state'], 'capacity_stabilizing')
                result = await asyncio.wait_for(queue.get(), 4)
                self.assertEqual(result['execution_state'], 'confirmed')
            finally:
                task.cancel(); await asyncio.gather(task, return_exceptions=True)

    async def test_existing_ready_gpu_without_new_event_can_write_zero_to_one(self):
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual([x['replicas'] for x in self.writes], [1])
        self.assertNotIn('ready_replicas', self.writes[0])
        self.assertEqual(self.state.read()['models']['1']['target'], 1)
        self.assertIsNone(self.journal.read())
        self.assertEqual(await self.advance(), 'idle')
        self.assertEqual(len(self.writes), 1)

    async def test_main_loop_lazy_v2_factory_executes_only_the_adopted_writer(self):
        self.writer.clock = time.monotonic
        queue = asyncio.Queue()
        signals = SimpleNamespace(session=None, changed=asyncio.Event())
        with patch('maas_platform.replica_observe.LOG.info', side_effect=lambda _, p: queue.put_nowait(p)):
            task = asyncio.create_task(run(None, self.listing, signals,
                                           SimpleNamespace(refresh=lambda: self.policy),
                                           writer_factory=lambda _: self.writer))
            try:
                result = await asyncio.wait_for(queue.get(), 5)
                self.assertEqual(result['execution_state'], 'confirmed')
                self.assertTrue(result['write_attempted'])
                self.assertEqual(result['effective_startup_limit'], 1)
                self.assertEqual(len(self.writes), 1)
            finally:
                task.cancel(); await asyncio.gather(task, return_exceptions=True)

    async def test_explicit_pause_blocks_and_external_image_change_does_not_require_readoption(self):
        self.state.path.unlink()
        self.assertEqual(await self.advance(), 'adoption_required')
        self.state.adopt(self.policy, self.rows['models'], expected_targets={1: 0})
        self.state.pause()
        self.assertEqual(await self.advance(), 'controller_paused')
        self.state.adopt(self.policy, self.rows['models'], expected_targets={1: 0})
        self.state.set_paused(False, pending_guard=self.journal.read)
        self.rows['models'][1]['image_name'] = 'external-image'
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(self.writes[0]['image_name'], 'external-image')
        self.assertFalse(self.state.read()['paused'])

    async def test_config_change_at_satisfied_target_sends_no_native_update(self):
        self.set_running(2)
        self.rows['models'][1].update(image_name='externally-updated-image', backend_parameters=['new-option'])
        self.rows['models'][1]['env'].update(GPUSTACK_MODEL_RAM_CLAIM='64', SERVICE_OPTION='new')
        self.assertEqual(await self.advance(), 'idle')
        self.assertEqual(self.writes, [])
        self.assertFalse(self.state.read()['paused'])
        self.assertEqual(self.state.read()['last_configuration_change']['model_ids'], [1])

    async def test_resource_claim_change_uses_live_value_and_writes_only_the_replica_difference(self):
        self.rows['models'][1].update(image_name='new-image', backend_parameters=['new-option'])
        self.rows['models'][1]['env'].update(GPUSTACK_MODEL_VRAM_CLAIM='8', GPUSTACK_MODEL_RAM_CLAIM='32')
        before = model_settings(deepcopy(self.rows['models'][1]))
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(self.observer.view['plan']['policy_target'], {1: 1})
        self.assertEqual(self.observer.view['plan']['vram_claim_bytes'], {1: 8})
        self.assertEqual({key for key, value in self.writes[0].items() if value != before[key]}, {'replicas'})
        # No policy file change or readoption is needed for a new native cost.
        self.set_running(1)
        self.rows['models'][1]['env']['GPUSTACK_MODEL_VRAM_CLAIM'] = '4'
        self.assertEqual(await self.advance(), 'idle')  # Old 8 still fills the first GPU.
        self.rows['workers'][5] = worker(5)
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual([row['replicas'] for row in self.writes], [1, 2])
        self.assertEqual(self.writes[-1]['env']['GPUSTACK_MODEL_VRAM_CLAIM'], '4')

    async def test_invalid_resource_claim_blocks_planning_without_pausing_and_recovers_when_fixed(self):
        self.rows['models'][1]['env']['GPUSTACK_MODEL_VRAM_CLAIM'] = 'invalid'
        self.assertEqual(await self.advance(), 'waiting_for_stable_snapshot')
        self.assertEqual(json.loads((self.state.directory/'status.json').read_text())['reason'], 'resource_claim_invalid')
        self.assertFalse(self.state.read()['paused'])
        self.assertEqual(self.writes, [])
        self.rows['models'][1]['env']['GPUSTACK_MODEL_VRAM_CLAIM'] = '4'
        self.assertEqual(await self.advance(), 'confirmed')

    async def test_resource_and_image_edits_while_paused_are_used_after_explicit_resume(self):
        self.state.pause()
        self.rows['models'][1]['image_name'] = 'edited-while-paused'
        self.rows['models'][1]['env']['GPUSTACK_MODEL_VRAM_CLAIM'] = '8'
        self.assertEqual(await self.advance(), 'controller_paused')
        self.assertEqual(self.writes, [])
        self.state.set_paused(False, pending_guard=self.journal.read)
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(self.observer.view['plan']['policy_target'], {1: 1})
        self.assertEqual(self.writes[0]['image_name'], 'edited-while-paused')
        self.assertEqual(self.writes[0]['env']['GPUSTACK_MODEL_VRAM_CLAIM'], '8')

    async def test_configuration_edit_at_final_get_replans_without_rolling_back_the_edit(self):
        original = self.writer.request
        edited = False

        async def request(method, path, body=None):
            nonlocal edited
            if method == 'GET' and path == '/v2/models/1' and self.journal.read() is not None and not edited:
                edited = True
                self.rows['models'][1].update(image_name='changed-during-planning')
                self.rows['models'][1]['env']['GPUSTACK_MODEL_VRAM_CLAIM'] = '8'
            return await original(method, path, body)

        self.writer.request = request
        self.assertEqual(await self.advance(), 'deployment_changed_before_dispatch')
        self.assertEqual(self.writes, []); self.assertIsNone(self.journal.read())
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(self.writes[0]['image_name'], 'changed-during-planning')
        self.assertEqual(self.writes[0]['env']['GPUSTACK_MODEL_VRAM_CLAIM'], '8')

    async def test_send_boundary_rejects_any_non_replica_configuration_difference(self):
        async def bad_write(adapter, action):
            row = deepcopy(self.rows['models'][1])
            await adapter.request('PUT', '/v2/models/1',
                                  {**model_settings(row), 'replicas': action.after, 'image_name': 'unwanted-image'})

        with patch.object(NativeAdapter, 'write', new=bad_write):
            self.assertEqual(await self.advance(), 'non_replica_update_rejected')
        self.assertEqual(self.writes, [])
        self.assertIsNone(self.journal.read())
        self.assertFalse(self.writer.write_attempted)

    async def test_unknown_write_and_subsequent_config_edit_remains_readonly_conflict(self):
        self.outcome = 'before_commit_timeout'
        self.assertEqual(await self.advance(), 'unresolved')
        original = self.journal.read()
        self.rows['models'][1]['image_name'] = 'new-image'
        self.assertEqual(await self.advance(), 'conflict')
        self.assertEqual(self.journal.read(), original)
        self.assertEqual(len(self.writes), 1)

    async def test_external_reset_to_zero_is_automatically_restored_even_for_identical_old_action(self):
        self.assertEqual(await self.advance(), 'confirmed')
        self.rows['model-instances'].clear()
        self.rows['models'][1].update(replicas=0, ready_replicas=0)
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual([row['replicas'] for row in self.writes], [1, 1])
        self.assertEqual(self.state.read()['models']['1']['target'], 1)
        self.assertIsNone(self.journal.read())

    async def test_paused_external_changes_never_write_until_explicit_resume(self):
        self.state.pause()
        self.rows['models'][1]['replicas'] = 5
        self.assertEqual(await self.advance(), 'controller_paused')
        self.assertEqual(self.state.read()['models']['1']['target'], 0)
        self.assertEqual(self.writes, [])
        self.state.set_paused(False, pending_guard=self.journal.read)
        # No healthy instances need protecting; converge down even before all
        # externally requested instances have appeared in the native inventory.
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(self.writes[0]['replicas'], 4)

    def set_running(self, count, *, ready=None):
        ready = count if ready is None else ready
        self.rows['models'][1].update(replicas=count, ready_replicas=ready)
        self.rows['model-instances'] = {
            i: dict(id=i, model_id=1, worker_id=4 if i <= ready else None,
                    gpu_indexes=[0] if i <= ready else None,
                    computed_resource_claim={'vram': {'0': int(self.rows['models'][1]['env']['GPUSTACK_MODEL_VRAM_CLAIM'])}} if i <= ready else None,
                    state='running' if i <= ready else 'pending')
            for i in range(1, count+1)}
        claim = int(self.rows['models'][1]['env']['GPUSTACK_MODEL_VRAM_CLAIM'])
        self.rows['workers'][4]['status']['gpu_devices'][0]['memory']['allocated'] = ready * claim

    def add_automatic_deployment(self):
        raw = config(mode='apply')
        raw['models']['2'] = dict(raw['models']['1'])
        raw['reconcile']['stability_s'] = 0
        self.policy = self.refresh_value = ControlPolicy(raw, allow_apply=True)
        self.writer.model_caps = {1: 2, 2: 2}
        self.rows['models'][2] = dict(model(), id=2, name='second',
                                      gpu_selector={'gpu_ids': [], 'gpus_per_replica': 1})
        self.state.adopt(self.policy, self.rows['models'], expected_targets={1: 0, 2: 0})

    async def test_fixed_zero_replica_does_not_block_other_start_or_repeat_warning(self):
        self.add_automatic_deployment()
        self.rows['models'][1]['gpu_selector'] = {'gpu_ids': ['private-worker:cuda:0']}
        with self.assertLogs('maas_platform.replica_reconcile', level='WARNING') as log:
            self.assertEqual(await self.advance(), 'confirmed')
            self.assertEqual(await self.advance(), 'idle')
        self.assertEqual(len(log.output), 1)
        self.assertIn('fixed_gpu', log.output[0])
        self.assertNotIn('private-worker', log.output[0])
        self.assertEqual([r['name'] for r in self.writes], ['second'])
        self.assertEqual(self.writes[0]['gpu_selector'], {'gpu_ids': [], 'gpus_per_replica': 1})
        plan = self.observer.view['plan']
        self.assertTrue(plan['snapshot_complete'])
        self.assertEqual(plan['unsupported_placement'], {1: 'fixed_gpu'})
        self.assertEqual(plan['policy_target'][1], 0)

    async def test_null_gpu_ids_cannot_trigger_unsafe_positive_replica_put(self):
        self.add_automatic_deployment()
        row = self.rows['models'][1]
        for selector in ({}, {'gpus_per_replica': 1}, {'gpu_ids': None, 'gpus_per_replica': 1}):
            row['gpu_selector'] = selector
            await self.advance()
            plan = self.observer.view['plan']
            self.assertEqual(plan['unsupported_placement'], {1: 'gpu_ids_required'})
            self.assertEqual(plan['policy_target'][1], 0)
            self.assertEqual(row['gpu_selector'], selector)
            self.assertIsNone(self.journal.read())
        self.assertEqual([r['name'] for r in self.writes], ['second'])
        # After an operator fixes the list, ordinary planning resumes.
        self.rows['models'][2]['ready_replicas'] = 1
        self.rows['model-instances'][1].update(state='running', worker_id=4, gpu_indexes=[0],
                                                computed_resource_claim={'vram': {'0': 4}})
        row['gpu_selector'] = {'gpu_ids': [], 'gpus_per_replica': 1}
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual([r['name'] for r in self.writes], ['second', 'ocr'])

    async def test_only_automatic_deployment_can_shrink_above_cap(self):
        self.add_automatic_deployment()
        self.set_running(3)
        self.rows['models'][1]['worker_selector'] = {'worker-name': 'fixed'}
        self.rows['models'][2].update(replicas=3, ready_replicas=3)
        rows = self.rows['model-instances']
        for ident, row in list(rows.items()):
            rows[ident+3] = dict(row, id=ident+3, model_id=2)
        self.assertEqual(await self.advance(), 'confirmed')
        plan = self.observer.view['plan']
        self.assertEqual(plan['unsupported_placement'], {1: 'fixed_worker'})
        self.assertEqual(plan['policy_target'][1], 3)
        self.assertEqual([(r['name'], r['replicas']) for r in self.writes], [('second', 2)])

    async def test_selector_change_before_write_then_stable_does_not_remove_healthy_replicas(self):
        self.set_running(3)
        await self.observer.tick(None, self.listing, self.policy, subscribed=False)
        self.rows['models'][1]['gpu_selector'] = {'gpu_ids': ['old:cuda:0']}
        self.assertEqual(await self.writer.reconcile(self.policy, self.observer, refresh=lambda: self.policy),
                         'native_snapshot_changed')
        for changes in ({}, {'gpu_selector': {'gpus_per_replica': 2}},
                        {'gpu_selector': {'gpus_per_replica': True}},
                        {'gpu_selector': {'unknown': 1}},
                        {'gpu_selector': None, 'distributed_inference_across_workers': True}):
            self.rows['models'][1].update(changes)
            for _ in range(2):
                self.assertEqual(await self.advance(), 'idle')
                self.assertEqual(self.observer.view['plan']['policy_target'], {1: 3})
        self.assertEqual(self.writes, [])
        self.assertIsNone(self.journal.read())

    async def test_external_over_scale_shrinks_one_at_a_time_to_capacity_not_old_target(self):
        self.set_running(4)
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(await self.advance(), 'idle')
        self.assertEqual([row['replicas'] for row in self.writes], [3, 2])
        self.assertEqual(self.state.read()['models']['1']['target'], 2)
        self.assertEqual(self.rows['models'][1]['ready_replicas'], 2)

    async def test_transient_final_get_replans_after_backoff(self):
        self.set_running(4)
        async def unavailable(method, path, body=None):
            if path == '/v2/models/1' and self.journal.read() is not None:
                raise TimeoutError()
            return await self.request(method, path, body)
        self.writer.request = unavailable
        self.assertEqual(await self.advance(), 'downscale_retry_scheduled')
        self.assertIsNone(self.journal.read())
        self.assertFalse(self.writer.write_attempted)
        self.writer.request = self.request
        self.set_running(5)
        self.now += 4
        self.assertEqual(await self.advance(), 'downscale_retry_backoff')
        self.assertEqual(self.writes, [])
        self.now += 1
        self.assertEqual(await self.writer.reconcile(
            self.policy, self.observer, refresh=lambda: self.policy), 'downscale_retry_backoff')
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual([row['replicas'] for row in self.writes], [4])

    async def test_downscale_connection_refusal_backs_off_caps_and_warns_once(self):
        self.set_running(4)
        key = self.root/'test-key'
        key.write_text('test-only')
        key.chmod(0o600)
        transport = LocalManagement('http://127.0.0.1:8000', key)
        # Inject at TCP connect so urllib's real exception wrapping and send boundary run.
        self.enterContext(patch('socket.create_connection',
                                side_effect=[ConnectionRefusedError(), TimeoutError()] * 3))
        attempts = []

        async def request(method, path, body=None):
            if method == 'PUT':
                attempts.append(path)
                return await transport(method, path, body)
            return await self.request(method, path, body)

        self.writer.request = request
        with self.assertLogs('maas_platform.replica_writer_v2', level='WARNING') as alerts:
            for attempt, delay in enumerate((5, 10, 20, 40, 60, 60), 1):
                self.assertEqual(await self.advance(), 'downscale_retry_scheduled')
                self.assertFalse(self.writer.write_attempted)
                self.assertIsNone(self.journal.read())
                self.assertEqual(await self.writer.reconcile(
                    self.policy, self.observer, refresh=lambda: self.policy), 'waiting_for_stable_snapshot')
                self.now += delay-1
                self.assertEqual(await self.advance(), 'downscale_retry_backoff')
                self.assertEqual(len(attempts), attempt)
                self.now += 1
        self.assertEqual(len(alerts.records), 1)
        self.writer.request = self.request
        self.state.pause()
        self.assertEqual(await self.advance(), 'controller_paused')
        self.state.set_paused(False, pending_guard=self.journal.read)
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual([row['replicas'] for row in self.writes], [3])
        self.assertEqual(self.writer.downscale_retries, {})

    async def test_busy_final_dispatch_lock_is_known_unsent(self):
        self.set_running(3)
        async def contend(method, path, body=None):
            if method == 'GET' and path == '/v2/models/1':
                self.enterContext(self.state.locked())
            return await self.request(method, path, body)
        self.writer.request = contend
        self.assertEqual(await self.advance(), 'downscale_retry_scheduled')
        self.assertEqual(self.writes, [])
        self.assertFalse(self.writer.write_attempted)
        self.assertIsNone(self.journal.read())

    async def test_timeout_after_tcp_connection_uses_readback_only(self):
        self.set_running(3)
        key = self.root/'test-key'
        key.write_text('test-only')
        key.chmod(0o600)
        transport = LocalManagement('http://127.0.0.1:8000', key)
        async def request(method, path, body=None):
            if method == 'PUT':
                return await transport(method, path, body)
            return await self.request(method, path, body)
        self.writer.request = request
        with patch('socket.create_connection') as connect, patch(
                'http.client.HTTPConnection.getresponse', side_effect=TimeoutError()):
            self.assertEqual(await self.advance(), 'unresolved')
            self.assertTrue(connect.return_value.sendall.called)
            self.now += 120
            self.assertEqual(await self.advance(), 'unresolved')
            connect.assert_called_once()
        self.assertIsNotNone(self.journal.read())

    async def test_capacity_recovery_during_backoff_cancels_downscale(self):
        self.parallel(maximum=4)
        self.set_running(4)
        async def unavailable(method, path, body=None):
            if method == 'GET' and path == '/v2/models/1':
                raise HTTPError('test', 503, 'Unavailable', {}, None)
            return await self.request(method, path, body)
        self.writer.request = unavailable
        self.assertEqual(await self.advance(), 'downscale_retry_scheduled')
        self.writer.request = self.request
        self.rows['workers'][4]['status']['gpu_devices'][0]['memory']['total'] = (1 << 30) + 16
        self.now += 60
        self.assertEqual(await self.advance(), 'idle')
        self.assertEqual(self.writes, [])
        self.assertEqual(self.writer.downscale_retries, {})

    async def test_fresh_downscale_preserves_scope_across_lost_response_and_restart(self):
        self.set_running(4)
        self.outcome = 'after_commit_timeout'
        self.assertEqual(await self.advance(), 'unresolved')
        pending = self.journal.read()
        self.assertEqual((pending.before, pending.after), (4, 3))
        self.observer = ReconcileObserve(native_devices, self.gate, state_directory=self.root/'state',
                                         clock=lambda: self.now, wall_clock=lambda: self.now)
        self.state = self.observer.state
        self.writer = self.make_writer()
        control = self.observer.pending_control
        saved = control.read()
        self.assertEqual(saved['models'], {})
        with patch.object(self.policy, 'owner', self.policy.owner + 1):
            with self.assertRaisesRegex(ValueError, 'scope changed'):
                control.observe(self.policy, {}, {}, {}, None, pending=pending)
        self.assertEqual(control.read(), saved)
        self.assertEqual(self.journal.read(), pending)

        plan = await self.observer.tick(None, self.listing, self.policy, subscribed=False,
                                        pending_journal=self.journal)
        self.assertEqual(plan['execution_state'], 'pending_write_read_only')
        self.assertFalse(plan['writes_enabled'])
        self.assertIsNotNone(saved['scope'])
        self.assertEqual(await self.writer.reconcile(self.policy, self.observer, refresh=lambda: self.policy),
                         'confirmed')
        self.assertEqual(self.state.read()['models']['1']['target'], 3)
        self.assertIsNone(self.journal.read())
        self.assertEqual(len(self.writes), 1)

    async def test_downscale_put_errors_with_old_target_only_read_even_after_restart(self):
        self.set_running(4)
        for err in (HTTPError('test', 503, 'Unavailable', {}, None),
                    HTTPError('test', 429, 'Too many requests', {}, None),
                    URLError(ConnectionResetError()), TimeoutError(), ValueError('invalid response')):
            with self.subTest(error=repr(err)):
                methods = []
                async def request(method, path, body=None):
                    methods.append(method)
                    if method == 'PUT':
                        raise err
                    return await self.request(method, path, body)
                self.writer.request = request
                self.assertEqual(await self.advance(), 'unresolved')
                self.assertTrue(self.writer.write_attempted)
                self.writer = self.make_writer()
                self.writer.request = request
                self.now += 120
                self.assertEqual(await self.advance(), 'unresolved')
                self.assertIsNotNone(self.journal.read())
                # A later native read finally sees the update and the completed deletion.
                self.set_running(3)
                self.assertEqual(await self.advance(), 'confirmed')
                self.assertEqual(methods.count('PUT'), 1)
                self.assertIsNone(self.journal.read())
                self.set_running(4)

    async def test_permanent_final_get_rejection_does_not_schedule_write_retry(self):
        self.set_running(4)
        async def forbidden(method, path, body=None):
            if method == 'GET' and path == '/v2/models/1':
                raise HTTPError('test', 403, 'Forbidden', {}, None)
            return await self.request(method, path, body)
        self.writer.request = forbidden
        self.assertEqual(await self.advance(), 'downscale_preflight_rejected')
        self.assertEqual(self.writes, [])
        self.assertEqual(self.writer.downscale_retries, {})
        self.assertIsNone(self.journal.read())

    async def test_one_deployments_retry_wait_allows_other_downscale(self):
        raw = config(mode='apply')
        raw['models']['2'] = dict(raw['models']['1'], priority=1)
        raw['reconcile']['stability_s'] = 0
        self.policy = ControlPolicy(raw, allow_apply=True)
        self.refresh_value = self.policy
        self.writer.model_caps = {1: 2, 2: 2}
        self.set_running(3)
        self.rows['models'][2] = dict(self.rows['models'][1], id=2, name='second')
        rows = self.rows['model-instances']
        for ident, row in list(rows.items()):
            rows[ident+3] = dict(row, id=ident+3, model_id=2)
        self.state.adopt(self.policy, self.rows['models'], expected_targets={1: 3, 2: 3})
        failed = []
        async def request(method, path, body=None):
            if method == 'GET' and path.startswith('/v2/models/') and not failed:
                failed.append(int(path.rsplit('/', 1)[1]))
                raise ConnectionResetError()
            return await self.request(method, path, body)
        self.writer.request = request
        self.assertEqual(await self.advance(), 'downscale_retry_scheduled')
        self.assertEqual(await self.advance(), 'confirmed')
        other = ({1, 2} - set(failed)).pop()
        self.assertEqual(self.rows['models'][failed[0]]['replicas'], 3)
        self.assertEqual(self.rows['models'][other]['replicas'], 2)

    async def test_over_scale_within_policy_cap_shrinks_when_current_gpu_capacity_is_smaller(self):
        raw = config(mode='apply'); raw['models']['1']['max_replicas'] = 8
        raw['reconcile']['stability_s'] = 0
        self.policy = ControlPolicy(raw, allow_apply=True); self.refresh_value = self.policy
        self.writer.model_caps[1] = 8
        self.set_running(3)
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(self.writes[0]['replicas'], 2)
        self.assertEqual(self.observer.view['plan']['capacity_target'], {1: 2})

    async def test_worst_case_healthy_removal_protects_last_service_replica(self):
        self.set_running(3, ready=1)
        self.assertEqual(await self.advance(), 'idle')  # Unknown Pending cause is not permission to shrink.
        self.assertEqual(self.observer.view['plan']['pending_control'][1]['state'],
                         'pending_not_confirmed_resource_shortage')
        self.assertEqual(self.writes, [])
        self.assertIsNone(self.journal.read())

    async def test_capacity_loss_keeps_minimum_service_target(self):
        self.set_running(2)
        self.rows['workers'][4]['state'] = 'not_ready'
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(await self.advance(), 'idle')
        self.assertEqual([row['replicas'] for row in self.writes], [1])

    async def test_downscale_pending_deletion_can_only_recover_readonly_while_paused(self):
        self.set_running(3); self.outcome = 'defer_scale_down'
        self.assertEqual(await self.advance(), 'converging')
        self.state.pause()
        self.assertEqual(await self.advance(), 'converging')
        self.assertEqual(len(self.writes), 1)
        del self.rows['model-instances'][3]
        self.rows['models'][1]['ready_replicas'] = 2
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(await self.advance(), 'controller_paused')
        self.assertIsNone(self.journal.read())
        self.assertEqual(len(self.writes), 1)

    async def test_downscale_timeout_is_never_replayed_or_rebased(self):
        self.set_running(3); self.outcome = 'before_commit_timeout'
        self.assertEqual(await self.advance(), 'unresolved')
        self.rows['models'][1]['replicas'] = 4
        self.assertEqual(await self.advance(), 'conflict')
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.state.read()['models']['1']['target'], 3)
        self.assertIsNotNone(self.journal.read())

    async def test_pause_before_downscale_transport_also_prevents_the_write(self):
        self.set_running(3); self.pause_on_refresh = True
        self.assertEqual(await self.advance(), 'control_ownership_changed')
        self.assertEqual(self.writes, [])
        self.assertIsNone(self.journal.read())

    async def test_observe_does_not_correct_external_counts(self):
        self.set_running(3)
        self.policy = policy('observe', stability=0); self.refresh_value = self.policy
        self.assertEqual(await self.advance(), 'observe')
        self.assertEqual(self.writes, [])
        self.assertEqual(self.state.read()['models']['1']['target'], 0)

    async def test_external_edit_at_final_get_is_known_unsent_not_an_unknown_write(self):
        original = self.writer.request
        edited = False

        async def request(method, path, body=None):
            nonlocal edited
            if method == 'GET' and path == '/v2/models/1' and self.journal.read() is not None and not edited:
                edited = True
                self.rows['models'][1]['replicas'] = 1
            return await original(method, path, body)

        self.writer.request = request
        self.assertEqual(await self.advance(), 'deployment_changed_before_dispatch')
        self.assertEqual(self.writes, [])
        self.assertFalse(self.writer.write_attempted)
        self.assertIsNone(self.journal.read())
        self.set_running(1)
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual([row['replicas'] for row in self.writes], [2])

    async def test_unknown_response_with_old_target_is_not_retried(self):
        self.outcome = 'before_commit_timeout'
        self.assertEqual(await self.advance(), 'unresolved')
        self.writer = self.make_writer()
        self.assertEqual(await self.advance(), 'unresolved')
        self.assertEqual(len(self.writes), 1)
        self.assertIsNotNone(self.journal.read())

    async def test_lost_success_response_recovers_in_observe_without_resending(self):
        self.outcome = 'after_commit_timeout'
        self.assertEqual(await self.advance(), 'unresolved')
        self.policy = policy('observe', stability=0); self.refresh_value = self.policy
        self.writer = self.make_writer()
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.state.read()['models']['1']['target'], 1)
        self.assertIsNone(self.journal.read())

    async def test_confirmation_persistence_failure_keeps_pending_until_recovered(self):
        with patch.object(self.state, 'confirm', side_effect=OSError('disk failure')):
            self.assertEqual(await self.advance(), 'confirmation_unresolved')
        self.assertIsNotNone(self.journal.read())
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(len(self.writes), 1)

    async def test_required_missing_pressure_still_freezes(self):
        self.policy = policy('apply', pressure_mode='required', stability=0)
        self.refresh_value = self.policy
        self.assertEqual(await self.advance(), 'pressure_unavailable')
        self.assertFalse(self.writer.write_attempted)
        self.assertEqual(self.writes, [])

    async def test_advisory_grace_survives_process_rebuild_and_then_cools_down(self):
        self.policy = policy('apply', pressure_mode='advisory', stability=0)
        self.refresh_value = self.policy
        self.assertEqual(await self.advance(), 'pressure_unknown_grace')
        self.now = 131; self.writer = self.make_writer()
        self.assertEqual(await self.advance(), 'confirmed')
        self.running(); self.now = 140
        self.assertEqual(await self.advance(), 'degraded_write_cooldown')
        self.now = 192
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual([row['replicas'] for row in self.writes], [1, 2])

    async def test_explicit_first_replica_fastpath_does_not_need_missing_data_grace(self):
        self.policy = policy('apply', pressure_mode='advisory', stability=0)
        self.policy.startup = replace(self.policy.startup, first_replica_fastpath=True)
        self.refresh_value = self.policy
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(len(self.writes), 1)

    async def test_healthy_high_pressure_never_uses_unknown_fallback(self):
        self.policy = policy('apply', pressure_mode='advisory', stability=0)
        self.refresh_value = self.policy
        for stamp in (100, 200):
            self.now = stamp
            self.sample.write_text(json.dumps({'observed_at': stamp, 'worker_ids': [4],
                                               'signals': {'network_rx_mib_s': 200}})); self.sample.chmod(0o600)
            self.assertEqual(await self.advance(), 'pressure_high')
        self.assertEqual(self.writes, [])

    async def test_policy_changed_before_transport_clears_unsent_journal(self):
        self.invalidate_on_get = True
        self.assertEqual(await self.advance(), 'policy_changed')
        self.assertEqual(self.writes, [])
        self.assertIsNone(self.journal.read())

    async def test_operator_pause_before_transport_prevents_native_update(self):
        self.pause_on_refresh = True
        self.assertEqual(await self.advance(), 'control_ownership_changed')
        self.assertEqual(self.writes, [])
        self.assertIsNone(self.journal.read())

    async def test_unknown_write_on_unapproved_runtime_keeps_journal(self):
        self.outcome = 'before_commit_timeout'
        self.assertEqual(await self.advance(), 'unresolved')
        self.version = 'v2.3.0'
        with self.assertRaises(ValueError):
            await self.advance()
        self.assertIsNotNone(self.journal.read())
        self.assertEqual(len(self.writes), 1)

    async def test_expired_snapshot_and_wrong_authorization_do_not_write(self):
        await self.observer.tick(None, self.listing, self.policy, subscribed=False)
        self.now += 31
        self.assertEqual(await self.writer.reconcile(self.policy, self.observer,
                                                    refresh=lambda: self.policy), 'snapshot_expired')
        self.assertEqual(self.writes, [])
        self.writer.model_caps = {1: 1}
        self.assertEqual(await self.advance(), 'deployment_scope_not_authorized')

    async def test_scheduler_filled_fields_do_not_look_like_manual_configuration_change(self):
        self.outcome = 'native_filled_fields'
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(self.state.check(self.policy, self.rows['models']), 'adopted')

    async def test_native_metadata_filled_between_adoption_and_dispatch_refreshes_receipt_baseline(self):
        self.rows['models'][1].update(categories=['llm'], distributable=False)
        self.assertEqual(await self.advance(), 'confirmed')
        self.assertEqual(self.state.read()['models']['1']['target'], 1)
        self.assertIsNone(self.journal.read())

    async def test_operator_adoption_is_explicit_and_never_updates_native_models(self):
        self.state.path.unlink()
        with self.assertRaises(ValueError):
            await control('adopt', self.writer, self.policy, {1: 1}, refresh=lambda: self.policy)
        result = await control('adopt', self.writer, self.policy, {1: 0}, refresh=lambda: self.policy)
        self.assertFalse(result['native_models_updated'])
        self.assertEqual(result['adopted_targets'], {'1': 0})
        result = await control('pause', self.writer, self.policy, {}, refresh=lambda: self.policy)
        self.assertTrue(result['paused'])
        self.assertEqual(self.writes, [])

    async def test_operator_cannot_adopt_while_unknown_write_exists(self):
        self.outcome = 'before_commit_timeout'
        self.assertEqual(await self.advance(), 'unresolved')
        with self.assertRaises(ValueError):
            await control('adopt', self.writer, self.policy, {1: 0}, refresh=lambda: self.policy)
        self.assertIsNotNone(self.journal.read())

    def test_operator_target_parser_rejects_duplicates_and_invalid_ids(self):
        self.assertEqual(targets(['1=0', '2=3']), {1: 0, 2: 3})
        for values in (['1=0', '1=1'], ['0=1'], ['1=-1'], ['1=1=2']):
            with self.assertRaises(ValueError):
                targets(values)

    def test_disabled_capable_environment_does_not_require_a_pressure_feed(self):
        key = self.root/'key'; key.write_text('test-private-key'); key.chmod(0o600)
        environment = {
            'MAAS_REPLICA_APPLY_CLUSTER': '1', 'MAAS_REPLICA_APPLY_MODEL_CAPS': '{"1":2}',
            'MAAS_REPLICA_WRITE_JOURNAL': str(self.root/'write.json'),
            'MAAS_REPLICA_MANAGEMENT_URL': 'http://127.0.0.1:18080',
            'MAAS_REPLICA_MANAGEMENT_KEY_FILE': str(key),
        }
        with patch.dict(os.environ, environment, clear=True):
            writer = ReconcileWriter.from_environment()
        self.assertIsNone(writer.pressure.path)
        self.assertEqual(writer.model_caps, {1: 2})

    def test_operator_status_cli_reads_local_state_without_a_native_api_call(self):
        config = self.root/'policy.json'
        # Keep the full contract fixture in sync with the CLI parser, not a mock Policy object.
        config.write_text(json.dumps({
            'schema_version': 2, 'revision': 1,
            'scope': {'cluster_id': 1, 'owner_principal_id': 1},
            'models': {'1': {'vram_claim_bytes': 4, 'max_replicas': 2}},
            'execution': {'mode': 'observe', 'scale_up_batch_max': 1,
                          'max_inflight_global': 1, 'max_inflight_per_cluster': 1},
            'reconcile': {}, 'pressure': {'mode': 'disabled'},
        })); config.chmod(0o600)
        environment = dict(os.environ, MAAS_REPLICA_ENABLE_APPLY='1',
                           MAAS_REPLICA_APPLY_CLUSTER='1', MAAS_REPLICA_APPLY_MODEL_CAPS='{"1":2}',
                           MAAS_REPLICA_WRITE_JOURNAL=str(self.root/'write.json'),
                           MAAS_REPLICA_STATE_DIR=str(self.root/'state'),
                           MAAS_REPLICA_MANAGEMENT_URL='http://127.0.0.1:1',
                           MAAS_REPLICA_MANAGEMENT_KEY_FILE=str(self.root/'not-read-for-status'))
        environment.pop('MAAS_REPLICA_PRESSURE_FILE', None)
        result = subprocess.run([sys.executable, '-m', 'maas_platform.replica_control', 'status',
                                 '--policy', str(config)], env=environment, capture_output=True,
                                text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)['read_only'])
        self.assertFalse(json.loads(result.stdout)['native_models_updated'])


if __name__ == '__main__':
    unittest.main()
