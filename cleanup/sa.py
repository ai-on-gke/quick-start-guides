import re

from google.cloud import iam_admin_v1
from googleapiclient import discovery
from googleapiclient.errors import HttpError

# CI workload accounts are named <app>-sa-<short sha>-<build id>, cut at 30 characters.
CI_WORKLOAD_SA = re.compile(r"^(jupyter|rag|ray)-sa-(4-(rag|sec)-)?[0-9a-f]{7}-[0-9a-f]{5,8}$")
BUILD_LOCATIONS = ["global", "us-central1"]


def is_ci_sa(email: str, project_id: str) -> bool:
    account_id, _, domain = email.partition("@")
    if domain != f"{project_id}.iam.gserviceaccount.com":
        return False
    return account_id.startswith("tf-gke-ml-") or bool(CI_WORKLOAD_SA.match(account_id))


def has_ongoing_builds(project_id: str) -> bool:
    builds = discovery.build("cloudbuild", "v1", cache_discovery=False).projects().locations().builds()
    for location in BUILD_LOCATIONS:
        request = builds.list(
            parent=f"projects/{project_id}/locations/{location}",
            filter='status="PENDING" OR status="QUEUED" OR status="WORKING"',
        )
        while request is not None:
            response = request.execute()
            if response.get("builds"):
                return True
            request = builds.list_next(request, response)
    return False


def remove_project_bindings(project_id: str, emails: list, attempts: int = 3) -> None:
    projects = discovery.build("cloudresourcemanager", "v1", cache_discovery=False).projects()
    members = {f"serviceAccount:{email}" for email in emails}
    for attempt in range(1, attempts + 1):
        # Version 3 is needed to read and write back conditional bindings unchanged.
        policy = projects.getIamPolicy(
            resource=project_id, body={"options": {"requestedPolicyVersion": 3}}
        ).execute()
        removed = 0
        bindings = []
        for binding in policy.get("bindings", []):
            kept = [member for member in binding["members"] if member not in members]
            removed += len(binding["members"]) - len(kept)
            if kept:
                bindings.append({**binding, "members": kept})
        if not removed:
            return
        policy.update(bindings=bindings, version=3)
        try:
            projects.setIamPolicy(resource=project_id, body={"policy": policy}).execute()
            print(f"Removed {removed} project role bindings of CI service accounts")
            return
        except HttpError as e:
            # The policy changed since it was read, so read it again.
            if e.resp.status != 409 or attempt == attempts:
                raise


def run(project_id: str, sas_to_save: list):
    iam_admin_client = iam_admin_v1.IAMClient()
    # List accounts before checking builds, so an account created by a build that starts later is never listed.
    accounts = iam_admin_client.list_service_accounts(
        request=iam_admin_v1.ListServiceAccountsRequest(name=f"projects/{project_id}")
    )
    emails = [account.email for account in accounts if is_ci_sa(account.email, project_id)]
    print(f"Service accounts to delete: {len(emails)}")
    if not emails:
        return

    try:
        if sas_to_save or has_ongoing_builds(project_id):
            print("Skip service accounts, since a CI cluster or build may still use them.")
            return
        remove_project_bindings(project_id, emails)
    except Exception as e:
        print(f"Error before deleting service accounts, keeping all of them: {e}")
        return

    for email in emails:
        try:
            iam_admin_client.delete_service_account(
                request=iam_admin_v1.DeleteServiceAccountRequest(name=f"projects/{project_id}/serviceAccounts/{email}")
            )
            print(f"Deleted a service account: {email}")
        except Exception as e:
            print(f"Error while deleting {email}: {e}")
