"""Public model contracts for the standalone MaaS replica regulator."""
from functools import partial

from maas_replica_apply import ScaleUp
from maas_replica_native import binding


MODEL_UPDATE_FIELDS = frozenset("""
    source huggingface_repo_id huggingface_filename model_scope_model_id model_scope_file_path local_path
    name description meta replicas ready_replicas categories placement_strategy cpu_offloading
    distributed_inference_across_workers worker_selector gpu_selector backend backend_version
    backend_parameters image_name run_command env restart_on_error distributable extended_kv_cache
    speculative_config generic_proxy lora_list cluster_id owner_principal_id access_policy
""".split())
PUBLIC_ONLY = {'id', 'created_at', 'updated_at', 'has_stale_lora_instances'}
MODEL_UPDATE_FIELDS_231 = MODEL_UPDATE_FIELDS | {
    'disaggregation', 'gather', 'gpu_type_selector', 'native_anthropic_api',
    'revision_history_limit', 'roles', 'scaling_schedule',
}
PUBLIC_ONLY_231 = PUBLIC_ONLY | {
    'state', 'state_message', 'role_status', 'stale', 'degradations', 'restarting_since', 'deleted_at',
}
CONTRACTS = {
    'v2.2.3': (MODEL_UPDATE_FIELDS, PUBLIC_ONLY),
    'v2.3.1': (MODEL_UPDATE_FIELDS_231, PUBLIC_ONLY_231),
}


def serializer_for(version):
    if version not in CONTRACTS:
        raise ValueError('Unapproved GPUStack version')
    return partial(model_settings, contract=CONTRACTS[version])


def model_settings(row, *, contract=None):
    # Observation has no write authority. Adoption and writes pin the contract to /version.
    fields, public = contract or CONTRACTS['v2.3.1' if 'revision_history_limit' in row else 'v2.2.3']
    if not fields <= row.keys() or row.keys() - fields - public:
        raise ValueError('GPUStack deployment schema differs from the verified public model contract')
    # The scheduler owns readiness. GPUStack updates only explicitly set fields.
    return {key: row[key] for key in fields if key != 'ready_replicas'}


def deployment_binding(row):
    # ModelPublic strips internal LoRA names. Avoid round-tripping those settings.
    if row.get('lora_list'):
        raise ValueError('LoRA deployments are outside the MaaS Apply scope')
    return binding(row, serializer=model_settings)


def from_environment(*, policy=None):
    if policy is not None and getattr(policy, 'schema_version', 1) == 2:
        from .replica_writer_v2 import ReconcileWriter
        return ReconcileWriter.from_environment()
    return ScaleUp.from_environment(serializer=serializer_for('v2.2.3'))
