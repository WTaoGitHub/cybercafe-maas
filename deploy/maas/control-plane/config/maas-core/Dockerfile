ARG MAAS_BASE_IMAGE=cybercafe-maas-control:q4out151-3ad22bd4
FROM ${MAAS_BASE_IMAGE}

# Preserve the observer's publication trace and the executor's transport trace.
COPY maas_platform/capacity_observe.py maas_platform/ocr_connector.py /app/maas_platform/
COPY maas_platform/api_entry.py maas_platform/api.py maas_platform/diagnostics.py maas_platform/capacity_trace.py /app/maas_platform/
COPY maas_platform/adapters.py maas_platform/worker.py maas_platform/observe.py /app/maas_platform/
COPY maas_platform/capacity_admission.py maas_platform/service.py maas_platform/sync_ingress.py /app/maas_platform/
COPY maas_platform/structure_trace.py maas_platform/inference_trace.py maas_platform/limits.py maas_platform/chat_stream.py maas_platform/responses_stream.py /app/maas_platform/
COPY maas_platform/migrations/030_usage_request_links.sql /app/maas_platform/migrations/
COPY maas_platform/usage_requests.py /app/maas_platform/
RUN python -B -c "from maas_platform import api, api_entry, observe, worker"
