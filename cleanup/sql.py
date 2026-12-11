import re
from datetime import datetime, timedelta, timezone

from googleapiclient import discovery
from googleapiclient.errors import HttpError
from oauth2client.client import GoogleCredentials
from google.cloud import container_v1beta1

# CI instance names end in <short sha>-<build id>: pgvector-instance-*, pgvector-sec-* and ml-<tutorial>-*.
CI_INSTANCE = re.compile(r"^(pgvector-instance|pgvector-sec|ml-[a-z0-9-]+)-([0-9a-f]{7})-([0-9a-f]{8})$")


def gke_cluster_exists(short_sha: str, build_id: str, clusters: list) -> list:
    return [cluster.name for cluster in clusters if short_sha in cluster.name and build_id in cluster.name]


def is_old(create_time: str, hours: int) -> bool:
    created = datetime.fromisoformat(create_time.replace("Z", "+00:00"))
    return datetime.now(timezone.utc) - created > timedelta(hours=hours)


def delete_sql_instance(service, project_id, instance):
    try:
        service.instances().delete(project=project_id, instance=instance).execute()
        print(f"Deleted sql instance: {instance}")
    except HttpError as e:
        print(f"Error deleting sql instance {instance}: {e}")


def run(project_id: str, hours: int):
    credentials = GoogleCredentials.get_application_default()
    service = discovery.build('sqladmin', 'v1beta4', credentials=credentials)
    sql_request = service.instances().list(project=project_id)

    gke_client = container_v1beta1.ClusterManagerClient()
    gke_request = container_v1beta1.ListClustersRequest(
        project_id=project_id,
        zone="-",
    )
    gke_response = gke_client.list_clusters(request=gke_request)

    while sql_request is not None:
        sql_response = sql_request.execute()
        for database_instance in sql_response.get("items", []):
            instance = database_instance["name"]
            match = CI_INSTANCE.match(instance)
            if not match:
                continue
            if not is_old(database_instance["createTime"], hours):
                print(f"Skip sql instance {instance}, since it's age under {hours} hours.")
                continue
            clusters = gke_cluster_exists(match.group(2), match.group(3), gke_response.clusters)
            if clusters:
                print(f"Skip sql instance {instance}, since there is a GKE cluster: {clusters}")
                continue
            delete_sql_instance(service, project_id, instance)

        sql_request = service.instances().list_next(previous_request=sql_request, previous_response=sql_response)
