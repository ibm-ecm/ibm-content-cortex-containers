###############################################################################
#
# Licensed Materials - Property of IBM
#
# (C) Copyright IBM Corp. 2024. All Rights Reserved.
#
# US Government Users Restricted Rights - Use, duplication or
# disclosure restricted by GSA ADP Schedule Contract with IBM Corp.
#
###############################################################################

import os
from pathlib import Path

from rich import print
from rich.panel import Panel
from rich.text import Text

from ..utilities.prerequisites_utilites import write_yaml_to_file, write_log_to_file
from ..utilities.kubernetes_utilites import read_pod_log_text


# Create a MustGather Class

class MustGather:

    def __init__(self, console, namespace, logger=None, mustgather_folder="", deployment_details=dict, operator_details={}, kube=None):
        self._logger = logger
        self._console = console
        self._deployment_details = deployment_details
        self._operator_details = operator_details
        self._kube = kube
        self._mustgather_folder = mustgather_folder
        self._namespace = namespace
        self._version = "5.7.0"
        self._cr_name = ""
        if "name" in self._deployment_details.keys():
            self._cr_name = deployment_details["name"]
        if "version" in deployment_details.keys():
            self._version = deployment_details["version"]
        elif "release" in operator_details.keys():
            self._version = operator_details["release"]

    def to_dict(self):
        return {
            "deployment_details": self._deployment_details,
            "operator_details": self._operator_details,
            "mustgather_folder": self._mustgather_folder,
            "namespace": self._namespace,
            "cr_name": self._cr_name
        }

    def collect_cluster_info(self, progress):
        # Number of tasks = 4

        # Create folder for secrets if it does not exist
        cluster_folder_path = os.path.join(self._mustgather_folder, "cluster")
        if not os.path.exists(cluster_folder_path):
            os.makedirs(cluster_folder_path)
        try:

            self._logger.info("Collecting cluster version information")
            path = os.path.join(
                f"{cluster_folder_path}",
                "cluster_version.yaml",
            )
            if os.path.isfile(path):
                self._logger.info("Log already collected in the previous step. Skipping...")
            else:
                version_response = self._kube.get_version()
                write_yaml_to_file(version_response, path)
        except Exception as e:
            self._logger.info("Unable to retrieve version information, caught %s Skipping...", e)

        try:
            self._logger.info("Collecting cluster events")
            path = os.path.join(
                f"{cluster_folder_path}",
                "events.yaml",
            )
            if os.path.isfile(path):
                self._logger.info("Log already collected in the previous step. Skipping...")
            else:
                version_response = self._kube.get_events(self._namespace)
                write_yaml_to_file(version_response, path)


        except Exception as e:
            self._logger.info("Unable to retrieve events, caught %s Skipping...", e)

        try:
            self._logger.info("Collecting cluster node information")
            path = os.path.join(
                f"{cluster_folder_path}",
                "nodes.yaml",
            )
            if os.path.isfile(path):
                self._logger.info("Log already collected in the previous step. Skipping...")
            else:
                nodes = self._kube.get_nodes()
                write_yaml_to_file(nodes, path)

        except Exception as e:
            self._logger.info("Unable to retrieve nodes, caught %s Skipping...", e)

        try:
            self._logger.info("Collecting node resource allocations and usage")
            path = os.path.join(
                f"{cluster_folder_path}",
                "nodeusage.yaml",
            )
            if os.path.isfile(path):
                self._logger.info("Log already collected in the previous step. Skipping...")
            else:
                node = self._kube.get_node_top()
                write_yaml_to_file(node, path)

        except Exception as e:
            self._logger.info("Unable to retrieve node usage information, caught %s Skipping...", e)


    # Function to collect secrets information.
    def collect_secret_info(self, progress, secrets=[], content_user_secrets=[], ai_services_user_secrets=[], wdu_user_secrets=[], vault_enabled=False, operator_pods_by_type=None):

        # Create folder for secrets if it does not exist
        secrets_folder_path = os.path.join(self._mustgather_folder, "secrets")
        if not os.path.exists(secrets_folder_path):
            os.makedirs(secrets_folder_path)

        if vault_enabled:
            self._logger.info("Vault mode enabled – collecting secrets from operator pod(s)")

            if not operator_pods_by_type:
                self._logger.info("No operator pods provided for vault secret collection. Skipping...")
                return

            # vault supported operators
            operator_folder_map = {
                "content":          "content-operator",
                "ai-services":      "ai-services-operator",
                "enhanced-extraction": "wdu-services-operator",
            }

            for op_type, pods in operator_pods_by_type.items():
                if not pods:
                    self._logger.info(f"No pods found for operator type '{op_type}'. Skipping vault secret collection for this operator.")
                    continue

                folder_name = operator_folder_map.get(op_type, op_type)
                op_secrets_path = os.path.join(secrets_folder_path, folder_name)
                if not os.path.exists(op_secrets_path):
                    os.makedirs(op_secrets_path)

                pod = pods[0]
                self._logger.info(f"Collecting vault secrets from operator pod: {pod} (type: {op_type})")

                for src_dir in ("/tmp/secrets", "/tmp/certificates"):
                    dir_name = src_dir.split("/")[-1]
                    dest_path = os.path.join(op_secrets_path, dir_name)
                    if not os.path.exists(dest_path):
                        os.makedirs(dest_path)
                    self._logger.info(f"Copying {src_dir} from pod {pod} to {dest_path}")
                    copied = self._kube.copy_files_from_pod(
                        pod_name=pod,
                        namespace=self._namespace,
                        src_path=src_dir,
                        dest_path=dest_path,
                        file_filter="*",
                    )
                    if not copied:
                        self._logger.info(f"Nothing copied from {src_dir} on pod {pod} – path may not exist.")

                # Verify that every expected content user secrets are present
                if content_user_secrets and op_type == "content":
                    secrets_dest = os.path.join(op_secrets_path, "secrets")
                    certs_dest   = os.path.join(op_secrets_path, "certificates")

                    collected_secrets_dirs = set()
                    if os.path.exists(secrets_dest):
                        collected_secrets_dirs = {f for f in os.listdir(secrets_dest) if os.path.isdir(os.path.join(secrets_dest, f))}

                    collected_certs_dirs = set()
                    if os.path.exists(certs_dest):
                        collected_certs_dirs = {f for f in os.listdir(certs_dest) if os.path.isdir(os.path.join(certs_dest, f))}

                    for secret_name in content_user_secrets:
                        if secret_name in collected_secrets_dirs:
                            self._logger.info(f"✓ Vault secret verified: '{secret_name}' found in {secrets_dest}")
                        elif secret_name in collected_certs_dirs:
                            self._logger.info(f"✓ Vault secret verified: '{secret_name}' found in {certs_dest}")
                        else:
                            self._logger.warning(f"✗ Vault secret missing: '{secret_name}' not found in {secrets_dest} or {certs_dest}")

                # Verify that every expected ai services user secrets are present
                if ai_services_user_secrets and op_type == "ai-services":
                    secrets_dest = os.path.join(op_secrets_path, "secrets")
                    certs_dest   = os.path.join(op_secrets_path, "certificates")

                    collected_secrets_dirs = set()
                    if os.path.exists(secrets_dest):
                        collected_secrets_dirs = {f for f in os.listdir(secrets_dest) if os.path.isdir(os.path.join(secrets_dest, f))}

                    collected_certs_dirs = set()
                    if os.path.exists(certs_dest):
                        collected_certs_dirs = {f for f in os.listdir(certs_dest) if os.path.isdir(os.path.join(certs_dest, f))}

                    for secret_name in ai_services_user_secrets:
                        if secret_name in collected_secrets_dirs:
                            self._logger.info(f"✓ Vault secret verified: '{secret_name}' found in {secrets_dest}")
                        elif secret_name in collected_certs_dirs:
                            self._logger.info(f"✓ Vault secret verified: '{secret_name}' found in {certs_dest}")
                        else:
                            self._logger.warning(f"✗ Vault secret missing: '{secret_name}' not found in {secrets_dest} or {certs_dest}")

                # Verify WDU user secrets (ibm-ccx-wdu-providers-secret, and ibm-ccx-wdu-wxai-secret
                # when WatsonX AI is enabled) are present in vault mode. A missing secret only
                # logs a warning.
                if wdu_user_secrets and op_type == "enhanced-extraction":
                    secrets_dest = os.path.join(op_secrets_path, "secrets")
                    certs_dest   = os.path.join(op_secrets_path, "certificates")

                    collected_secrets_dirs = set()
                    if os.path.exists(secrets_dest):
                        collected_secrets_dirs = {f for f in os.listdir(secrets_dest) if os.path.isdir(os.path.join(secrets_dest, f))}

                    collected_certs_dirs = set()
                    if os.path.exists(certs_dest):
                        collected_certs_dirs = {f for f in os.listdir(certs_dest) if os.path.isdir(os.path.join(certs_dest, f))}

                    for secret_name in wdu_user_secrets:
                        if secret_name in collected_secrets_dirs:
                            self._logger.info(f"✓ Vault secret verified: '{secret_name}' found in {secrets_dest}")
                        elif secret_name in collected_certs_dirs:
                            self._logger.info(f"✓ Vault secret verified: '{secret_name}' found in {certs_dest}")
                        else:
                            self._logger.warning(f"✗ Vault secret missing: '{secret_name}' not found in {secrets_dest} or {certs_dest}")

            self._logger.info("Vault secrets collection completed")

        try:
            self._logger.info("Starting Kubernetes secrets information collection")

            for secret in secrets:
                self._logger.info(f"Collecting secret: {secret} details")
                path = os.path.join(
                    f"{secrets_folder_path}",
                    f"{secret}.yaml",
                )
                if os.path.isfile(path):
                    self._logger.info("Log already collected in the previous step. Skipping...")
                else:
                    secret_response = self._kube.describe_secret(secret, self._namespace, progress)
                    if not secret_response:
                        # describe_secret() returns {} when the secret cannot be read (e.g. not
                        # found). Do not write an empty file that looks like a collected secret.
                        self._logger.warning(
                            f"Secret '{secret}' not found in namespace '{self._namespace}'. "
                            "Skipping...")
                        continue
                    write_yaml_to_file(secret_response, path)

            self._logger.info("Secrets information collection completed")

        except Exception as e:
            self._logger.info("Unable to retrieve secrets, caught %s Skipping...", e)

    # Function to collect configmap information
    def collect_configmap_info(self, progress, configmaps=[]):

        # Create folder for configmaps if it does not exist
        configmap_folder_path = os.path.join(self._mustgather_folder, "configmaps")
        if not os.path.exists(configmap_folder_path):
            os.makedirs(configmap_folder_path)

        try:
            self._logger.info("Starting ConfigMap information collection")

            for configmap in configmaps:
                self._logger.info(f"Collecting configmap: {configmap} info")
                path = os.path.join(
                    f"{configmap_folder_path}",
                    f"{configmap}.yaml",
                )
                if os.path.isfile(path):
                    self._logger.info("Log already collected in the previous step. Skipping...")
                else:
                    configmap_response = self._kube.describe_configmap(configmap, self._namespace)
                    write_yaml_to_file(configmap_response, path)

            self._logger.info("ConfigMap information collection completed")

        except Exception as e:
            self._logger.info("Unable to retrieve configmaps, caught %s Skipping...", e)

    # Function to collection deployment information
    def collect_deployment_info(self, progress, deployments=list):

        # Create folder for deployments if it does not exist
        deployment_folder_path = os.path.join(self._mustgather_folder, "deployments")
        if not os.path.exists(deployment_folder_path):
            os.makedirs(deployment_folder_path)

        try:
            self._logger.info("Starting Deployment information collection")

            for deployment in deployments:
                self._logger.info(f"Collecting deployment: {deployment} info")
                path = os.path.join(
                    f"{deployment_folder_path}",
                    f"{deployment}.yaml",
                )
                if os.path.isfile(path):
                    self._logger.info("Log already collected in the previous step. Skipping...")
                else:
                    deployment_response = self._kube.describe_deployment(deployment, self._namespace)
                    write_yaml_to_file(deployment_response, path)

            self._logger.info("Deployment information collection completed")

        except Exception as e:
            self._logger.info("Unable to retrieve deployments, caught %s Skipping...", e)

    # Function to collect ingress information
    def collect_ingress_info(self, progress, ingresses=[]):

        # Create folder for ingresses if it does not exist
        ingress_folder_path = os.path.join(self._mustgather_folder, "ingresses")
        if not os.path.exists(ingress_folder_path):
            os.makedirs(ingress_folder_path)

        try:
            self._logger.info("Starting Ingress information collection")

            for ingress in ingresses:
                self._logger.info(f"Collecting ingress: {ingress} info")
                path = os.path.join(
                    f"{ingress_folder_path}",
                    f"{ingress}.yaml",
                )
                if os.path.isfile(path):
                    self._logger.info("Log already collected in the previous step. Skipping...")
                else:
                    ingress_response = self._kube.describe_ingress(ingress, self._namespace)
                    write_yaml_to_file(ingress_response, path)

            self._logger.info("Ingress information collection completed")

        except Exception as e:
            self._logger.info("Unable to retrieve ingresses, caught %s Skipping...", e)

    # Function to collect route or ingress information
    def collect_route_info(self, progress, routes=[]):

        # Create folder for routes if it does not exist
        route_folder_path = os.path.join(self._mustgather_folder, "routes")
        if not os.path.exists(route_folder_path):
            os.makedirs(route_folder_path)

        try:
            self._logger.info("Starting Routes information collection")

            for route in routes:
                self._logger.info(f"Collecting route: {route} info")
                path = os.path.join(
                    f"{route_folder_path}",
                    f"{route}.yaml",
                )
                if os.path.isfile(path):
                    self._logger.info("Log already collected in the previous step. Skipping...")
                else:
                    route_response = self._kube.describe_route(route, self._namespace)
                    write_yaml_to_file(route_response, path)

            self._logger.info("Routes information collection completed")

        except Exception as e:
            self._logger.info("Unable to retrieve routes, caught %s Skipping...", e)


    # Function to collect all HorizonalPodAutoscaler information
    def collect_hpa_info(self, progress, hpas=[]):
        # Create folder for hpas if it does not exist
        hpa_folder_path = os.path.join(self._mustgather_folder, "hpas")
        if not os.path.exists(hpa_folder_path):
            os.makedirs(hpa_folder_path)

        try:
            self._logger.info("Starting HPA information collection")

            for hpa in hpas:
                self._logger.info(f"Collecting HPA: {hpa} info")
                path = os.path.join(
                    f"{hpa_folder_path}",
                    f"{hpa}.yaml",
                )
                if os.path.isfile(path):
                    self._logger.info("Log already collected in the previous step. Skipping...")
                else:
                    hpa_response = self._kube.describe_hpa(hpa, self._namespace)
                    write_yaml_to_file(hpa_response, path)

            self._logger.info("HPA information collection completed")

        except Exception as e:
            self._logger.info("Unable to retrieve HPAs, caught %s Skipping...", e)

    # Function to collect all PodDisruptionBudget information
    def collect_pdb_info(self, progress, pdbs=[]):
        pdb_folder_path = os.path.join(self._mustgather_folder, "pdbs")
        if not os.path.exists(pdb_folder_path):
            os.makedirs(pdb_folder_path)

        try:
            self._logger.info("Starting PDB information collection")

            for pdb in pdbs:
                self._logger.info(f"Collecting PDB: {pdb} info")
                path = os.path.join(
                    f"{pdb_folder_path}",
                    f"{pdb}.yaml",
                )
                if os.path.isfile(path):
                    self._logger.info("Already collected in the previous step. Skipping...")
                else:
                    pdb_response = self._kube.describe_pdb(pdb, self._namespace)
                    write_yaml_to_file(pdb_response, path)

            self._logger.info("PDB information collection completed")

        except Exception as e:
            self._logger.info("Unable to retrieve PDBs, caught %s Skipping...", e)

    # Function to collect Network Policy information
    def collect_network_policy_info(self, progress, network_policies=[]):

        # Create folder for network policies if it does not exist
        network_policy_folder_path = os.path.join(self._mustgather_folder, "network_policies")
        if not os.path.exists(network_policy_folder_path):
            os.makedirs(network_policy_folder_path)

        try:
            self._logger.info("Starting Network Policy information collection")

            for network_policy in network_policies:
                self._logger.info(f"Collecting network policy: {network_policy} info")
                path = os.path.join(
                    f"{network_policy_folder_path}",
                    f"{network_policy}.yaml",
                )
                if os.path.isfile(path):
                    self._logger.info("Log already collected in the previous step. Skipping...")
                else:
                    network_policy_response = self._kube.describe_network_policy(network_policy, self._namespace)
                    write_yaml_to_file(network_policy_response, path)

            self._logger.info("Network Policy information collection completed")

        except Exception as e:
            self._logger.info("Unable to retrieve network policies, caught %s Skipping...", e)

    # Function to collect service information
    def collect_service_info(self, progress, services=[]):

        # Create folder for services if it does not exist
        service_folder_path = os.path.join(self._mustgather_folder, "services")
        if not os.path.exists(service_folder_path):
            os.makedirs(service_folder_path)

        try:
            self._logger.info("Starting Service information collection")

            for service in services:
                self._logger.info(f"Collecting service: {service} info")
                path = os.path.join(
                    f"{service_folder_path}",
                    f"{service}.yaml",
                )
                if os.path.isfile(path):
                    self._logger.info("Log already collected in the previous step. Skipping...")
                else:
                    service_response = self._kube.describe_service(service, self._namespace)
                    write_yaml_to_file(service_response, path)

            self._logger.info("Service information collection completed")

        except Exception as e:
            self._logger.info("Unable to retrieve services, caught %s Skipping...", e)

    # Function to collect pvcs
    def collect_pvc_info(self, progress, pvcs=list):

        # Create folder for pvcs if it does not exist
        pvc_folder_path = os.path.join(self._mustgather_folder, "pvcs")
        if not os.path.exists(pvc_folder_path):
            os.makedirs(pvc_folder_path)

        try:
            self._logger.info("Starting PVC information collection")

            for pvc in pvcs:
                self._logger.info(f"Collecting PVC: {pvc} info")
                path = os.path.join(
                    f"{pvc_folder_path}",
                    f"{pvc}.yaml",
                )
                if os.path.isfile(path):
                    self._logger.info("Log already collected in the previous step. Skipping...")
                else:
                    pvc_response = self._kube.describe_pvc(pvc, self._namespace)
                    write_yaml_to_file(pvc_response, path)

            self._logger.info("PVC information collection completed")

        except Exception as e:
            self._logger.info("Unable to retrieve pvcs, caught %s Skipping...", e)

    # Function to collect every object in the namespace, regardless of owner or selected components.
    # Output layout:
    #   namespace-resources/<kind>/<name>.yaml           built-in kinds (StatefulSets, Jobs, ...)
    #   custom-resources/<group>/<plural>/<name>.yaml    IBM / OLM custom resources (Redis, PG, usage metering, ...)
    #   namespace-pods/<pod>/                            pod yaml + container logs for pods not collected elsewhere
    def collect_namespace_resources(self, progress, collect_sensitive=False, skip_log_pods=None):
        skip_log_pods = set(skip_log_pods or [])
        counts = {"objects": 0, "custom_resources": 0, "pods": 0}
        try:
            self._logger.info("Starting namespace-wide resource collection")

            objects_root = os.path.join(self._mustgather_folder, "namespace-resources")
            for kind, items in self._kube.list_namespace_objects(self._namespace, collect_sensitive).items():
                for name, content in items.items():
                    kind_folder = os.path.join(objects_root, kind)
                    os.makedirs(kind_folder, exist_ok=True)
                    write_yaml_to_file(content, os.path.join(kind_folder, f"{name}.yaml"))
                    counts["objects"] += 1

            cr_root = os.path.join(self._mustgather_folder, "custom-resources")
            for group, plural, name, content in self._kube.list_namespaced_custom_resources(self._namespace):
                cr_folder = os.path.join(cr_root, group, plural)
                os.makedirs(cr_folder, exist_ok=True)
                write_yaml_to_file(content, os.path.join(cr_folder, f"{name}.yaml"))
                counts["custom_resources"] += 1

            pods_root = os.path.join(self._mustgather_folder, "namespace-pods")
            for pod in self._kube.list_namespace_pods(self._namespace):
                pod_name = pod.metadata.name
                pod_folder = os.path.join(pods_root, pod_name)
                os.makedirs(pod_folder, exist_ok=True)
                write_yaml_to_file(pod, os.path.join(pod_folder, f"{pod_name}.yaml"))
                if pod_name not in skip_log_pods:
                    self._write_pod_logs(pod, pod_folder)
                counts["pods"] += 1

            self._logger.info(f"Namespace-wide resource collection completed: {counts}")
        except Exception as e:
            self._logger.info("Unable to collect namespace resources, caught %s Skipping...", e)
        return counts

    # Write logs of every container (init included) of a pod; also the previous logs of restarted containers
    def _write_pod_logs(self, pod, pod_folder):
        statuses = {}
        for status in (pod.status.container_statuses or []) + (pod.status.init_container_statuses or []):
            statuses[status.name] = status.restart_count or 0
        containers = (pod.spec.init_containers or []) + (pod.spec.containers or [])
        for container in containers:
            for previous in ([False, True] if statuses.get(container.name, 0) > 0 else [False]):
                try:
                    logs = read_pod_log_text(
                        self._kube.core_v1,
                        name=pod.metadata.name, namespace=self._namespace,
                        container=container.name, previous=previous)
                except Exception as e:
                    logs = f"Unable to collect logs: {e}"
                suffix = ".previous.log" if previous else ".log"
                write_log_to_file(logs, os.path.join(pod_folder, f"{container.name}{suffix}"))

    # Function to write CR file
    def write_cr_file(self, progress, name):
        try:
            self._logger.info("Collecting FNCM Custom Resource File")
            path = os.path.join(
                f"{self._mustgather_folder}",
                f"{self._cr_name}-cr.yaml",
            )
            if os.path.isfile(path):
                self._logger.info("Log already collected in the previous step. Skipping...")
            else:
                cr_response = self._kube.custom_resource

                self._logger.info(f"Collecting custom resource: {name} info")
                write_yaml_to_file(cr_response, path)
            self._logger.info("FNCM Custom Resource collection completed")

        except Exception as e:
            self._logger.info("Unable to retrieve CR, caught %s Skipping...", e)
    # Function to write AI Services CR file
    def write_ai_services_cr_file(self, progress, name=None):
        try:
            self._logger.info("Collecting AI Services Custom Resource File")
            
            # Get the CR from the cluster
            cr_response = self._kube.get_ai_services_cr(self._namespace, self._logger)
            
            if cr_response and "metadata" in cr_response:
                # Extract the actual CR name from the response
                actual_cr_name = cr_response["metadata"].get("name", name or "ccxaiservices")
                self._logger.info(f"Found AI Services CR: {actual_cr_name}")
                
                path = os.path.join(
                    f"{self._mustgather_folder}",
                    f"{actual_cr_name}-ai-services-cr.yaml",
                )
                
                if os.path.isfile(path):
                    self._logger.info("Log already collected in the previous step. Skipping...")
                else:
                    self._logger.info(f"Collecting AI Services custom resource: {actual_cr_name} info")
                    write_yaml_to_file(cr_response, path)
            else:
                self._logger.info("No AI Services CR found in namespace")
                
            self._logger.info("AI Services Custom Resource collection completed")

        except Exception as e:
            self._logger.info("Unable to retrieve AI Services CR, caught %s Skipping...", e)


    # Function to collect storage class information
    def collect_storage_class_info(self, progress, storage_classes=[]):

        # Create folder for storage if it does not exist
        storageclass_folder_path = os.path.join(self._mustgather_folder, "storageclasses")
        if not os.path.exists(storageclass_folder_path):
            os.makedirs(storageclass_folder_path)

        try:
            self._logger.info("Starting storage class information collection")

            for storage_class in storage_classes:
                self._logger.info(f"Collecting storage class: {storage_class} info")
                path = os.path.join(
                    f"{storageclass_folder_path}",
                    f"{storage_class}.yaml",
                )
                if os.path.isfile(path):
                    self._logger.info("Log already collected in the previous step. Skipping...")
                else:
                    storage_class_response = self._kube.describe_storage_class(storage_class)
                    write_yaml_to_file(storage_class_response, path)

            self._logger.info("Storage class information collection completed")

        except Exception as e:
            self._logger.info("Unable to retrieve storage classes, caught %s Skipping...", e)

    def collect_network_policy_templates(self,progress, operator_details):
        operator_pods = operator_details["pods"]

        try:
            self._logger.info("Starting network policy templates collection")
            policies_folder_path = os.path.join(self._mustgather_folder, "templates")
            if not os.path.exists(policies_folder_path):
                os.makedirs(policies_folder_path)
                self._logger.info(f"Creating Network Policy Templates folder: {policies_folder_path}")
            else:
                self._logger.info(f"Using existing Network Policy Templates folder: {policies_folder_path}")


            copied = self._kube.copy_files_from_pod(pod_name=operator_pods[0], namespace=self._namespace, src_path=f"/tmp/{self._namespace}/network-policies", dest_path=policies_folder_path)

            if not copied:
                return

            self._logger.info("Network policy templates collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve Network Policy Templates, caught %s Skipping...", e)
    
    def auto_apply_networkpolicy(self):
        # Get all yaml and yml files from the egress and ingress folders of each component
        egress_files = []
        ingress_files = []
        for component in ("Content", "IER", "ICCSAP", "CCXMO", "ai-services"):
            for direction, files in (("egress", egress_files), ("ingress", ingress_files)):
                folder_path = Path(self._mustgather_folder, "templates", component, direction)
                files.extend(folder_path.glob("*.yaml"))
                files.extend(folder_path.glob("*.yml"))
        if len(egress_files) == 0:
            self._logger.info(f"No egress network policy files found in CCXNetworkPolicies/{self._namespace}")
            print()
            print(Panel.fit(Text(f"No egress network policy files found in CCXNetworkPolicies/{self._namespace}/templates/*/egress/"), style="bold red"))
        if len(ingress_files) == 0:
            self._logger.info(f"No ingress network policy files found in CCXNetworkPolicies/{self._namespace}/templates/*/ingress/")
            print()
            print(Panel.fit(Text(f"No ingress network policy files found in CCXNetworkPolicies/{self._namespace}/templates/*/ingress/"), style="bold red"))
        if len(egress_files) == 0 and len(ingress_files) == 0:
            return

         # Apply each network policy file

        print()
        print(Panel.fit(Text(f"Applying Egress and Ingress Network Policies"), style="cyan"))
        self._logger.info("Applying egress and ingress network policies")

        for file in egress_files:
            # Get Filename from path
            file_name = os.path.basename(file)
            self._logger.info(f"Applying network policy file: {str(file)}")
            try:
                applied = self._kube.apply_cluster_resource_files(resource_type='network_policy', resource_file=str(file), namespace=self._namespace)
                if not applied:
                    self._logger.info(f"Failed to apply network policy file: {str(file_name)}")
                    print()
                    print(Text(f"Failed to apply network policy file: {str(file_name)}", style="bold red"))
                else:
                    self._logger.info(f"Successfully applied network policy file: {str(file_name)}")
                    print()
                    print(Text(f"Successfully applied network policy file: {str(file_name)}", style="bold green"))
            except Exception as e:
                self._logger.info(f"Failed to apply network policy file {str(file_name)}: {e}")
                continue


        for file in ingress_files :
            # Get Filename from path
            file_name = os.path.basename(file)
            self._logger.info(f"Applying network policy file: {str(file)}")
            try:
                applied = self._kube.apply_cluster_resource_files(resource_type='network_policy', resource_file=str(file), namespace=self._namespace)
                if not applied:
                    self._logger.info(f"Failed to apply network policy file: {str(file_name)}")
                    print()
                    print(Text(f"Failed to apply network policy file: {str(file_name)}", style="bold red"))
                else:
                    self._logger.info(f"Successfully applied network policy file: {str(file_name)}")
                    print()
                    print(Text(f"Successfully applied network policy file: {str(file_name)}", style="bold green"))
            except Exception as e:
                self._logger.info(f"Failed to apply network policy file {str(file_name)}: {e}")
                continue

        print()
        print(Panel.fit(Text(f"Successfully applied Egress and Ingress Network Policies", style="bold green")))
        self._logger.info("Applied egress and ingress network policies.")

    # Function to collect CPE information
    def collect_cpe_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for CPE if it does not exist
        cpe_folder_path = os.path.join(self._mustgather_folder, "cpe")
        if not os.path.exists(cpe_folder_path):
            os.makedirs(cpe_folder_path)

        cpe_pods = pods

        self._logger.info(f"Starting CPE Information Collection")

        try:
            if len(cpe_pods) == 0:
                return

            # Collect IBM Content Cortex Logs
            # Collection from the first pods as this shared in a PVC
            self._logger.info(f"Collecting IBM Content Cortex logs")
            path = os.path.join(
                f"{cpe_folder_path}",
                f"IBM Content Cortex",
            )
            if not os.path.exists(path):
                os.makedirs(path)

            self._kube.copy_files_from_pod(pod_name=cpe_pods[0], namespace=self._namespace,
                                                    src_path=f"/opt/ibm/wlp/usr/servers/defaultServer/IBM Content Cortex/",
                                                    dest_path=path,
                                                    file_filter=f'{self._cr_name}-cpe*/*.log')


            # Collect Configuration Files
            if collect_sensitive:
                self._logger.info(f"Collecting CPE configuration files")
                path = os.path.join(
                    f"{cpe_folder_path}",
                    f"ConfigDropins",
                )
                if not os.path.exists(path):
                    os.makedirs(path)

                self._kube.copy_files_from_pod(pod_name=cpe_pods[0], namespace=self._namespace,
                                                        src_path=f"/opt/ibm/wlp/usr/servers/defaultServer/configDropins/overrides",
                                                        dest_path=path)


            for pod in cpe_pods:
                self._logger.info(f"Collecting for CPE pod: {pod}")
                self.collect_pod_info(progress, cpe_folder_path, pod, init_containers, "cpe")

            self._logger.info(f"CPE information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve CPE, caught %s Skipping...", e)

    # Function to collect general pod information
    def collect_pod_info(self, progress, folder, pod, init_containers=list, component="", operator_type=None):
        # Create folder for pod info
        pod_path = os.path.join(f"{folder}", "pods", pod)
        if not os.path.exists(pod_path):
            os.makedirs(pod_path)

        # Components that log to stdout/stderr only (collected via kubectl logs).
        # Content operator is Java/Liberty; everything else logs to stdout.
        stdout_components = ["coremcp", "reasoning", "legalhold", "redaction", "guidedsearch", "wdu", "modelgateway"]
        
        # Operators that are Go or Python-based and log only to stdout.
        # Content operator is the only one that is Java/Liberty-based.
        stdout_operator_types = ["ai-services", "enhanced-extraction", "model-gateway", "cnpg", "redis"]
        if component == "operator" and operator_type in stdout_operator_types:
            stdout_components.append("operator")
        
        # Keep variable name used below
        python_components = stdout_components
        
        # Collect product version
        if component not in ["iccsap"]:
            self.get_component_version(pod, pod_path, progress)

        # For Python-based components, collect Python version instead of Java/Liberty
        if component in python_components:
            self._logger.info(f"Collecting Python version for component: {component}")
            self.get_python_version(pod, pod_path, progress)
            
            # Collect container logs directly (not Liberty logs)
            self._logger.info(f"Collecting container logs for component: {component}")
            self.get_container_logs(pod, pod_path, progress)
        else:
            # Java/Liberty-based components
            if component not in ["css", "operator", "iccsap"]:
                # Collect Liberty Version
                self.get_liberty_version(pod, pod_path, progress)

            # Collect Java Version
            self.get_java_version(pod, pod_path, progress)

            if component not in ["css", "operator", "iccsap"]:
                self.get_jvm_options(pod, pod_path, progress)

            # Collect Liberty Logs
            if component not in ["css", "operator", "iccsap"]:
                self._logger.info(f"Collecting liberty logs for component: {component}")

                self._kube.copy_files_from_pod(pod_name=pod, namespace=self._namespace,
                                                        src_path=f"/opt/ibm/wlp/usr/servers/defaultServer/logs/{pod}",
                                                        dest_path=pod_path,
                                                        file_filter=f'*')

        # Collect env variables (all components)
        self.get_environment_variables(pod, pod_path, progress)

        # Collect init-container logs
        for container in init_containers:
            self._logger.info(f"Collecting init-container logs: {container}")
            path = os.path.join(
                f"{pod_path}",
                f"{container}.log",
            )

            init_container_response = self._kube.get_init_container_logs(pod, self._namespace, container)
            write_log_to_file(init_container_response, path)

        # Collect pod yaml
        path = os.path.join(
            f"{pod_path}",
            f"{pod}.yaml",
        )

        cpe_response = self._kube.describe_pod(pod, self._namespace)
        write_yaml_to_file(cpe_response, path)

    def collect_ier_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for IER if it does not exist
        ier_folder_path = os.path.join(self._mustgather_folder, "ier")
        if not os.path.exists(ier_folder_path):
            os.makedirs(ier_folder_path)

        ier_pods = pods

        self._logger.info(f"Starting IER Information Collection")

        try:
            if len(ier_pods) == 0:
                return
            # Collect Configuration Files
            if collect_sensitive:
                self._logger.info(f"Collecting IER configuration files")
                path = os.path.join(
                    f"{ier_folder_path}",
                    f"ConfigDropins",
                )
                if not os.path.exists(path):
                    os.makedirs(path)

                self._kube.copy_files_from_pod(pod_name=ier_pods[0], namespace=self._namespace,
                                                        src_path=f"/opt/ibm/wlp/usr/servers/defaultServer/configDropins/overrides",
                                                        dest_path=path,
                                                        file_filter=f'*')

            for pod in ier_pods:
                self._logger.info(f"Collecting informations and logs for IER pod: {pod}")

                self.collect_pod_info(progress, ier_folder_path, pod, init_containers, "ier")

                self._logger.info(f"Collecting IER Plugin Configuration")

                # Collect plugin-cfg.xml
                command = ["cat", "/opt/ibm/wlp/usr/servers/defaultServer/logs/state/plugin-cfg.xml"]
                response = self._kube.pod_exec(pod, self._namespace, command)
                plugin_path = os.path.join(
                    f"{ier_folder_path}", "pods", f"{pod}", "plugin-cfg.xml"
                )
                with open(plugin_path, "w", encoding="utf8") as f:
                    f.write(response)

            self._logger.info(f"IER information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve IER, caught %s Skipping...", e)

    # Function to collect ICCSAP information
    def collect_iccsap_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for ICCSAP if it does not exist
        iccsap_folder_path = os.path.join(self._mustgather_folder, "iccsap")
        if not os.path.exists(iccsap_folder_path):
            os.makedirs(iccsap_folder_path)

        iccsap_pods = pods

        self._logger.info(f"Starting ICCSAP Information Collection")

        try:

            # Collect Configuration Files
            if collect_sensitive:
                self._logger.info(f"Collecting ICCSAP configuration files")
                path = os.path.join(
                    f"{iccsap_folder_path}",
                    f"ConfigDropins",
                )
                if not os.path.exists(path):
                    os.makedirs(path)

                self._kube.copy_files_from_pod(pod_name=iccsap_pods[0], namespace=self._namespace,
                                                        src_path=f"/opt/IBM/iccsap/instance",
                                                        dest_path=path,
                                                        file_filter=f'*')


            for pod in iccsap_pods:
                self._logger.info(f"Collecting informations and logs for ICCSAP pod: {pod}")

                pod_path = os.path.join(f"{iccsap_folder_path}", "pods", pod)
                if not os.path.exists(pod_path):
                    os.makedirs(pod_path)

                self._kube.copy_files_from_pod(pod_name=pod, namespace=self._namespace,
                                                        src_path=f"/opt/IBM/iccsap/logs/{pod}",
                                                        dest_path=pod_path,
                                                        file_filter=f'*')


                self.collect_pod_info(progress, iccsap_folder_path, pod, init_containers, "iccsap")

            self._logger.info(f"ICCSAP information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve ICCSAP, caught %s Skipping...", e)
    # Function to collect CCXMO information
    def collect_ccxmo_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for CCXMO if it does not exist
        ccxmo_folder_path = os.path.join(self._mustgather_folder, "ccxmo")
        if not os.path.exists(ccxmo_folder_path):
            os.makedirs(ccxmo_folder_path)

        ccxmo_pods = pods

        self._logger.info(f"Starting CCXMO Information Collection")

        try:
            if len(ccxmo_pods) == 0:
                self._logger.info(f"No CCXMO pods found")
                return

            # Collect Configuration Files
            if collect_sensitive:
                self._logger.info(f"Collecting CCXMO configuration files")
                path = os.path.join(
                    f"{ccxmo_folder_path}",
                    f"ConfigDropins",
                )
                if not os.path.exists(path):
                    os.makedirs(path)

                self._kube.copy_files_from_pod(pod_name=ccxmo_pods[0], namespace=self._namespace,
                                                        src_path=f"/opt/ibm/wlp/usr/servers/defaultServer/configDropins/overrides",
                                                        dest_path=path,
                                                        file_filter=f'*')


            for pod in ccxmo_pods:
                self._logger.info(f"Collecting information and logs for CCXMO pod: {pod}")

                self.collect_pod_info(progress, ccxmo_folder_path, pod, init_containers, "ccxmo")

            self._logger.info(f"CCXMO information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve CCXMO, caught %s Skipping...", e)


    # Function to collect CSS information
    def collect_css_info(self, progress, collect_sensitive, pods=list, init_containers=list, deployment_num=""):

        # Create folder for CSS if it does not exist
        css_folder_path = os.path.join(self._mustgather_folder, "css", f"css-deploy-{deployment_num}")
        if not os.path.exists(css_folder_path):
            os.makedirs(css_folder_path)

        css_pods = pods

        self._logger.info(f"Starting CSS Information Collection: css-deploy-{deployment_num}")

        try:
            if len(css_pods) == 0:
                self._logger.info(f"No CSS pods found!")
                return
            # Collect Configuration Files
            if collect_sensitive:
                self._logger.info(f"Collecting CSS configuration files")
                path = os.path.join(
                    f"{css_folder_path}",
                    f"Configuration",
                )
                if not os.path.exists(path):
                    os.makedirs(path)

                self._kube.copy_files_from_pod(pod_name=css_pods[0], namespace=self._namespace,
                                                        src_path=f"/opt/IBM/ContentSearchServices/CSS_Server/config",
                                                        dest_path=path,
                                                        file_filter=f'*')


            for pod in css_pods:
                self._logger.info(f"Collecting information and logs for CSS pod: {pod}")

                pod_path = os.path.join(f"{css_folder_path}", "pods", pod)
                if not os.path.exists(pod_path):
                    os.makedirs(pod_path)

                self._kube.copy_files_from_pod(pod_name=pod, namespace=self._namespace,
                                                src_path=f"/opt/IBM/ContentSearchServices/CSS_Server/log/{pod}",
                                                dest_path=pod_path,
                                                file_filter=f'*.log')


                self.collect_pod_info(progress, css_folder_path, pod, init_containers, "css")

            self._logger.info(f"CSS information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve CSS, caught %s Skipping...", e)

    # Function to collect GraphQL Information
    def collect_graphql_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for GraphQL if it does not exist
        graphql_folder_path = os.path.join(self._mustgather_folder, "graphql")
        if not os.path.exists(graphql_folder_path):
            os.makedirs(graphql_folder_path)

        graphql_pods = pods

        self._logger.info(f"Starting GraphQL Information Collection")

        try:
            if len(graphql_pods) == 0:
                self._logger.info(f"No GraphQL pods found")
                return
            # Collect Configuration Files
            if collect_sensitive:
                self._logger.info(f"Collecting GraphQL configuration files")
                path = os.path.join(
                    f"{graphql_folder_path}",
                    f"ConfigDropins",
                )
                if not os.path.exists(path):
                    os.makedirs(path)

                self._kube.copy_files_from_pod(pod_name=graphql_pods[0], namespace=self._namespace,
                                                        src_path=f"/opt/ibm/wlp/usr/servers/defaultServer/configDropins/overrides",
                                                        dest_path=path,
                                                        file_filter=f'*')

            for pod in graphql_pods:
                self._logger.info(f"Collecting information and logs for GraphQL pod: {pod}")

                self.collect_pod_info(progress, graphql_folder_path, pod, init_containers, "graphql")

            self._logger.info(f"GraphQL information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve GraphQL, caught %s Skipping...", e)

    # Function to ExternalShare Information
    def collect_es_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for ExternalShare if it does not exist
        externalshare_folder_path = os.path.join(self._mustgather_folder, "es")
        if not os.path.exists(externalshare_folder_path):
            os.makedirs(externalshare_folder_path)

        externalshare_pods = pods

        self._logger.info(f"Starting ExternalShare Information Collection")

        try:
            if len(externalshare_pods) == 0:
                self._logger.info(f"No ExternalShare pods found")
                return
            # Collect Configuration Files
            if collect_sensitive:
                self._logger.info(f"Collecting ExternalShare configuration files")
                path = os.path.join(
                    f"{externalshare_folder_path}",
                    f"ConfigDropins",
                )
                if not os.path.exists(path):
                    os.makedirs(path)

                self._kube.copy_files_from_pod(pod_name=externalshare_pods[0], namespace=self._namespace,
                                                        src_path=f"/opt/ibm/wlp/usr/servers/defaultServer/configDropins/overrides",
                                                        dest_path=path,
                                                        file_filter=f'*')


            for pod in externalshare_pods:
                self._logger.info(f"Collecting information and logs for ExternalShare pod: {pod}")

                self.collect_pod_info(progress, externalshare_folder_path, pod, init_containers, "es")

            self._logger.info(f"ExternalShare information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve ExternalShare, caught %s Skipping...", e)

    # Function to collect CMIS Information
    def collect_cmis_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for CMIS if it does not exist
        cmis_folder_path = os.path.join(self._mustgather_folder, "cmis")
        if not os.path.exists(cmis_folder_path):
            os.makedirs(cmis_folder_path)

        cmis_pods = pods

        self._logger.info(f"Starting CMIS Information Collection")

        try:
            if len(cmis_pods) == 0:
                self._logger.info(f"No CMIS pods found")
                return
            # Collect Configuration Files
            if collect_sensitive:
                self._logger.info(f"Collecting CMIS configuration files")
                path = os.path.join(
                    f"{cmis_folder_path}",
                    f"ConfigDropins",
                )
                if not os.path.exists(path):
                    os.makedirs(path)

                self._kube.copy_files_from_pod(pod_name=cmis_pods[0], namespace=self._namespace,
                                                        src_path=f"/opt/ibm/wlp/usr/servers/defaultServer/configDropins/overrides",
                                                        dest_path=path,
                                                        file_filter=f'*')


            for pod in cmis_pods:
                self._logger.info(f"Collecting information and logs for CMIS pod: {pod}")

                self.collect_pod_info(progress, cmis_folder_path, pod, init_containers, "cmis")

            self._logger.info(f"CMIS information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve CMIS, caught %s Skipping...", e)

    # Function to collect TaskManager Information
    def collect_tm_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for TaskManager if it does not exist
        taskmanager_folder_path = os.path.join(self._mustgather_folder, "tm")
        if not os.path.exists(taskmanager_folder_path):
            os.makedirs(taskmanager_folder_path)

        taskmanager_pods = pods

        self._logger.info(f"Starting TaskManager Information Collection")

        try:
            if len(taskmanager_pods) == 0:
                self._logger.info(f"No TaskManager pods found")
                return
            # Collect Configuration Files
            if collect_sensitive:
                self._logger.info(f"Collecting TaskManager configuration files")
                path = os.path.join(
                    f"{taskmanager_folder_path}",
                    f"ConfigDropins",
                )
                if not os.path.exists(path):
                    os.makedirs(path)

                self._kube.copy_files_from_pod(pod_name=taskmanager_pods[0], namespace=self._namespace,
                                                        src_path=f"/opt/ibm/wlp/usr/servers/defaultServer/configDropins/overrides",
                                                        dest_path=path,
                                                        file_filter=f'*')


            for pod in taskmanager_pods:
                self._logger.info(f"Collecting information and logs for TaskManager pod: {pod}")

                self.collect_pod_info(progress, taskmanager_folder_path, pod, init_containers, "tm")

            self._logger.info(f"TaskManager information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve TaskManager, caught %s Skipping...", e)

    # Function to collect Navigator information
    def collect_ban_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for Navigator if it does not exist
        navigator_folder_path = os.path.join(self._mustgather_folder, "ban")
        if not os.path.exists(navigator_folder_path):
            os.makedirs(navigator_folder_path)

        navigator_pods = pods

        self._logger.info(f"Starting Navigator Information Collection")

        try:
            if len(navigator_pods) == 0:
                self._logger.info(f"No Navigator pods found")
                return
            # Collect Configuration Files
            if collect_sensitive:
                self._logger.info(f"Collecting Navigator configuration files")
                path = os.path.join(
                    f"{navigator_folder_path}",
                    f"ConfigDropins",
                )
                if not os.path.exists(path):
                    os.makedirs(path)

                self._kube.copy_files_from_pod(pod_name=navigator_pods[0], namespace=self._namespace,
                                                        src_path=f"/opt/ibm/wlp/usr/servers/defaultServer/configDropins/overrides",
                                                        dest_path=path,
                                                        file_filter=f'*')


            for pod in navigator_pods:
                self._logger.info(f"Collecting information and logs for Navigator pod: {pod}")

                self.collect_pod_info(progress, navigator_folder_path, pod, init_containers, "ban")

            self._logger.info(f"Navigator information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve Navigator, caught %s Skipping...", e)

    # Function to collect Core MCP (AI Services) information
    def collect_coremcp_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for Core MCP if it does not exist
        coremcp_folder_path = os.path.join(self._mustgather_folder, "coremcp")
        if not os.path.exists(coremcp_folder_path):
            os.makedirs(coremcp_folder_path)

        coremcp_pods = pods

        self._logger.info(f"Starting Core MCP Information Collection")

        try:
            if len(coremcp_pods) == 0:
                self._logger.info(f"No Core MCP pods found")
                return

            for pod in coremcp_pods:
                self._logger.info(f"Collecting information and logs for Core MCP pod: {pod}")
                self.collect_pod_info(progress, coremcp_folder_path, pod, init_containers, "coremcp")

            self._logger.info(f"Core MCP information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve Core MCP, caught %s Skipping...", e)

    # Function to collect Reasoning Service (AI Services) information
    def collect_reasoning_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for Reasoning Service if it does not exist
        reasoning_folder_path = os.path.join(self._mustgather_folder, "reasoning")
        if not os.path.exists(reasoning_folder_path):
            os.makedirs(reasoning_folder_path)

        reasoning_pods = pods

        self._logger.info(f"Starting Reasoning Service Information Collection")

        try:
            if len(reasoning_pods) == 0:
                self._logger.info(f"No Reasoning Service pods found")
                return

            for pod in reasoning_pods:
                self._logger.info(f"Collecting information and logs for Reasoning Service pod: {pod}")
                
                # Collect standard pod information (version, env vars, pod yaml, container logs)
                self.collect_pod_info(progress, reasoning_folder_path, pod, init_containers, "reasoning")
                
                # Collect all logs from /app/logs directory (includes all subdirectories)
                self._logger.info(f"Collecting application logs from /app/logs for pod: {pod}")
                pod_path = os.path.join(reasoning_folder_path, "pods", pod)
                app_logs_path = os.path.join(pod_path, "app_logs")
                
                if not os.path.exists(app_logs_path):
                    os.makedirs(app_logs_path)
                
                # Copy all files and folders from /app/logs directory
                self._kube.copy_files_from_pod(
                    pod_name=pod,
                    namespace=self._namespace,
                    src_path="/app/logs",
                    dest_path=app_logs_path,
                    file_filter='*'
                )

            self._logger.info(f"Reasoning Service information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve Reasoning Service, caught %s Skipping...", e)

    # Function to collect Legal Hold MCP Server (AI Services) information
    def collect_legalhold_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for Legal Hold MCP Server if it does not exist
        legalhold_folder_path = os.path.join(self._mustgather_folder, "legalhold")
        if not os.path.exists(legalhold_folder_path):
            os.makedirs(legalhold_folder_path)

        legalhold_pods = pods

        self._logger.info(f"Starting Legal Hold MCP Server Information Collection")

        try:
            if len(legalhold_pods) == 0:
                self._logger.info(f"No Legal Hold MCP Server pods found")
                return

            for pod in legalhold_pods:
                self._logger.info(f"Collecting information and logs for Legal Hold MCP Server pod: {pod}")
                self.collect_pod_info(progress, legalhold_folder_path, pod, init_containers, "legalhold")

            self._logger.info(f"Legal Hold MCP Server information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve Legal Hold MCP Server, caught %s Skipping...", e)

    # Function to collect Redaction MCP Server (AI Services) information
    def collect_redaction_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for Redaction MCP Server if it does not exist
        redaction_folder_path = os.path.join(self._mustgather_folder, "redaction")
        if not os.path.exists(redaction_folder_path):
            os.makedirs(redaction_folder_path)

        redaction_pods = pods

        self._logger.info(f"Starting Redaction MCP Server Information Collection")

        try:
            if len(redaction_pods) == 0:
                self._logger.info(f"No Redaction MCP Server pods found")
                return

            for pod in redaction_pods:
                self._logger.info(f"Collecting information and logs for Redaction MCP Server pod: {pod}")
                self.collect_pod_info(progress, redaction_folder_path, pod, init_containers, "redaction")

            self._logger.info(f"Redaction MCP Server information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve Redaction MCP Server, caught %s Skipping...", e)

    # Function to collect Guided Search MCP Server (AI Services) information
    def collect_guidedsearch_info(self, progress, collect_sensitive, pods=list, init_containers=list):

        # Create folder for Guided Search MCP Server if it does not exist
        guidedsearch_folder_path = os.path.join(self._mustgather_folder, "guidedsearch")
        if not os.path.exists(guidedsearch_folder_path):
            os.makedirs(guidedsearch_folder_path)

        guidedsearch_pods = pods

        self._logger.info(f"Starting Guided Search MCP Server Information Collection")

        try:
            if len(guidedsearch_pods) == 0:
                self._logger.info(f"No Guided Search MCP Server pods found")
                return

            for pod in guidedsearch_pods:
                self._logger.info(f"Collecting information and logs for Guided Search MCP Server pod: {pod}")
                self.collect_pod_info(progress, guidedsearch_folder_path, pod, init_containers, "guidedsearch")

            self._logger.info(f"Guided Search MCP Server information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve Guided Search MCP Server, caught %s Skipping...", e)

    # Function to write WDU CR file
    def write_wdu_cr_file(self, progress):
        try:
            self._logger.info("Collecting WDU (Enhanced Extraction) Custom Resource File")
            cr_response = self._kube.get_wdu_cr(self._namespace, self._logger)
            if cr_response and "metadata" in cr_response:
                actual_cr_name = cr_response["metadata"].get("name", "ccxwduservices")
                self._logger.info(f"Found WDU CR: {actual_cr_name}")
                path = os.path.join(self._mustgather_folder, f"{actual_cr_name}-wdu-cr.yaml")
                if not os.path.isfile(path):
                    write_yaml_to_file(cr_response, path)
            else:
                self._logger.info("No WDU CR found in namespace")
            self._logger.info("WDU Custom Resource collection completed")
        except Exception as e:
            self._logger.info("Unable to retrieve WDU CR, caught %s Skipping...", e)

    # Function to write Model Gateway CR file
    def write_model_gateway_cr_file(self, progress):
        try:
            self._logger.info("Collecting Model Gateway Custom Resource File")
            cr_response = self._kube.get_model_gateway_cr(self._namespace, self._logger)
            if cr_response and "metadata" in cr_response:
                actual_cr_name = cr_response["metadata"].get("name", "modelgateway")
                self._logger.info(f"Found Model Gateway CR: {actual_cr_name}")
                path = os.path.join(self._mustgather_folder, f"{actual_cr_name}-model-gateway-cr.yaml")
                if not os.path.isfile(path):
                    write_yaml_to_file(cr_response, path)
            else:
                self._logger.info("No Model Gateway CR found in namespace")
            self._logger.info("Model Gateway Custom Resource collection completed")
        except Exception as e:
            self._logger.info("Unable to retrieve Model Gateway CR, caught %s Skipping...", e)

    # Function to collect WDU (Enhanced Extraction) information
    def collect_wdu_info(self, progress, collect_sensitive, pods=None, init_containers=None):
        if pods is None:
            pods = []
        if init_containers is None:
            init_containers = []

        wdu_folder_path = os.path.join(self._mustgather_folder, "wdu")
        if not os.path.exists(wdu_folder_path):
            os.makedirs(wdu_folder_path)

        self._logger.info(f"Starting WDU (Enhanced Extraction) Information Collection")

        try:
            if len(pods) == 0:
                self._logger.info(f"No WDU pods found")
                return

            for pod in pods:
                self._logger.info(f"Collecting information and logs for WDU pod: {pod}")
                self.collect_pod_info(progress, wdu_folder_path, pod, init_containers, "wdu")

            self._logger.info(f"WDU information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve WDU info, caught %s Skipping...", e)

    # Function to collect Model Gateway information
    def collect_model_gateway_info(self, progress, collect_sensitive, pods=None, init_containers=None):
        if pods is None:
            pods = []
        if init_containers is None:
            init_containers = []

        modelgateway_folder_path = os.path.join(self._mustgather_folder, "modelgateway")
        if not os.path.exists(modelgateway_folder_path):
            os.makedirs(modelgateway_folder_path)

        self._logger.info(f"Starting Model Gateway Information Collection")

        try:
            if len(pods) == 0:
                self._logger.info(f"No Model Gateway pods found")
                return

            for pod in pods:
                self._logger.info(f"Collecting information and logs for Model Gateway pod: {pod}")
                self.collect_pod_info(progress, modelgateway_folder_path, pod, init_containers, "modelgateway")

            self._logger.info(f"Model Gateway information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve Model Gateway info, caught %s Skipping...", e)

    # Collect RBAC Information

    def collect_rbac_info(self, progress, operator_details=dict):
        # Create folder for RBAC if it does not exist
        rbac_folder_path = os.path.join(self._mustgather_folder, "rbac")
        if not os.path.exists(rbac_folder_path):
            os.makedirs(rbac_folder_path)

        # Files are prefixed with the operator deployment name so several operators do not overwrite each other
        prefix = operator_details.get("deployment") or "operator"

        rbac_objects = [
            ("Role", operator_details.get("role"), "role.yaml", self._kube.describe_role),
            ("RoleBinding", operator_details.get("rolebinding"), "role_binding.yaml",
             self._kube.describe_role_binding),
            ("ServiceAccount", operator_details.get("service_account"), "service_account.yaml",
             self._kube.describe_service_account),
        ]

        for kind, name, filename, describe in rbac_objects:
            try:
                if not name:
                    self._logger.info(f"No {kind} resolved for {prefix}. Skipping...")
                    continue

                path = os.path.join(rbac_folder_path, f"{prefix}-{filename}")
                if os.path.isfile(path):
                    self._logger.info("Log already collected in the previous step. Skipping...")
                    continue

                response = describe(name, self._namespace)
                if response is None or not response:
                    self._logger.info(f"{kind} {name} not found in namespace {self._namespace}. Skipping...")
                else:
                    write_yaml_to_file(response, path)
            except Exception as e:
                self._logger.info("Unable to retrieve %s information, caught %s Skipping...", kind, e)

    # Function to collect Operator information (Content or AI Services)
    def collect_operator_info(self, progress, collect_sensitive, operator_details=dict):
        
        # Determine operator type and create appropriate folder
        operator_type = operator_details.get("operator_type", "content")
        
        operator_config = {
            "content": {
                "folder_name": "content-operator",
                "display_name": "Content Operator",
            },
            "ai-services": {
                "folder_name": "ai-services-operator",
                "display_name": "AI Services Operator",
            },
            "enhanced-extraction": {
                "folder_name": "wdu-services-operator",
                "display_name": "WDU Operator",
            },
            "model-gateway": {
                "folder_name": "model-gateway-operator",
                "display_name": "Model Gateway Operator",
            },
            "redis": {
                "folder_name": "redis-operator",
                "display_name": "Redis Operator",
            },
            "cnpg": {
                "folder_name": "pg-operator",
                "display_name": "CNPG Operator",
            },
        }

        config = operator_config.get(operator_type, operator_config["content"])

        operator_folder_name = config["folder_name"]
        operator_display_name = config["display_name"]
        
        # Create folder for operator if it does not exist
        operator_folder_path = os.path.join(self._mustgather_folder, "operator", operator_folder_name)
        if not os.path.exists(operator_folder_path):
            os.makedirs(operator_folder_path)

        operator_pods = operator_details["pods"]

        self._logger.info(f"Starting {operator_display_name} Information Collection")

        try:
            # Collect Deployment Information
            deployment = operator_details["deployment"]
            self._logger.info(f"Collecting information on deployment: {deployment}")
            path = os.path.join(
                f"{operator_folder_path}",
                f"{deployment}.yaml",
            )

            deployment_response = self._kube.describe_deployment(deployment, self._namespace)
            write_yaml_to_file(deployment_response, path)

            deployment_type = operator_details["type"]

            if deployment_type == "OLM":

                # Collect CSV Information
                csv = operator_details["installedCSV"]
                path = os.path.join(
                    f"{operator_folder_path}",
                    f"cluster-service-version.yaml",
                )

                csv_response = self._kube.describe_csv(csv, self._namespace)
                write_yaml_to_file(csv_response, path)


                # Collect Subscription Information
                subscription = operator_details["subscription"]
                self._logger.info(f"Collecting information on subscription: {subscription}")
                path = os.path.join(
                    f"{operator_folder_path}",
                    f"subscription.yaml",
                )

                subscription_response = self._kube.describe_subscription(subscription, self._namespace)
                write_yaml_to_file(subscription_response, path)

                # Collect CatalogSource Information

                catalogsource = operator_details["catalogSource"]
                catalogsource_namespace = operator_details["sourceNamespace"]
                self._logger.info(f"Collecting information on catalogsource: {catalogsource}")
                path = os.path.join(
                    f"{operator_folder_path}",
                    f"catalogsource.yaml",
                )

                catalogsource_response = self._kube.describe_catalogsource(catalogsource, catalogsource_namespace)
                write_yaml_to_file(catalogsource_response, path)

                # Collect OperatorGroup Information
                operator_group = operator_details["operatorGroup"]
                self._logger.info(f"Collecting information on operator group: {operator_group}")
                path = os.path.join(
                    f"{operator_folder_path}",
                    f"operatorgroup.yaml",
                )

                operator_group_response = self._kube.describe_operator_group(operator_group, self._namespace)
                write_yaml_to_file(operator_group_response, path)
            
            elif deployment_type == "HELM":
                # Collect Helm release information
                self._logger.info(f"Detected Helm installation for {operator_display_name}")
                
                # Get Helm release name from operator details
                helm_release = operator_details.get("helm_release", deployment)
                helm_namespace = operator_details.get("helm_namespace", self._namespace)
                
                self._logger.info(f"Collecting Helm values for release: {helm_release} in namespace: {helm_namespace}")
                
                # Collect Helm values using helm commands
                try:
                    import subprocess
                    
                    # Get the Helm values using helm get values command
                    self._logger.info(f"Running: helm get values {helm_release} -n {helm_namespace} --all")
                    values_cmd = [
                        "helm", "get", "values", helm_release,
                        "-n", helm_namespace,
                        "--all"
                    ]
                    
                    values_result = subprocess.run(values_cmd, capture_output=True, text=True, timeout=30)
                    
                    if values_result.returncode == 0 and values_result.stdout.strip():
                        # Save values.yaml
                        values_path = os.path.join(operator_folder_path, "helm-values.yaml")
                        with open(values_path, "w", encoding="utf8") as f:
                            f.write(values_result.stdout)
                        self._logger.info(f"✓ Saved Helm values to: {values_path}")
                    else:
                        error_msg = values_result.stderr if values_result.stderr else "No output returned"
                        self._logger.warning(f"Could not retrieve Helm values for {helm_release}: {error_msg}")
                    
                    # Also get the full Helm release manifest
                    self._logger.info(f"Running: helm get manifest {helm_release} -n {helm_namespace}")
                    manifest_cmd = [
                        "helm", "get", "manifest", helm_release,
                        "-n", helm_namespace
                    ]
                    
                    manifest_result = subprocess.run(manifest_cmd, capture_output=True, text=True, timeout=30)
                    
                    if manifest_result.returncode == 0 and manifest_result.stdout.strip():
                        manifest_path = os.path.join(operator_folder_path, "helm-manifest.yaml")
                        with open(manifest_path, "w", encoding="utf8") as f:
                            f.write(manifest_result.stdout)
                        self._logger.info(f"✓ Saved Helm manifest to: {manifest_path}")
                    else:
                        error_msg = manifest_result.stderr if manifest_result.stderr else "No output returned"
                        self._logger.warning(f"Could not retrieve Helm manifest for {helm_release}: {error_msg}")
                    
                    # Get Helm release notes
                    self._logger.info(f"Running: helm get notes {helm_release} -n {helm_namespace}")
                    notes_cmd = [
                        "helm", "get", "notes", helm_release,
                        "-n", helm_namespace
                    ]
                    
                    notes_result = subprocess.run(notes_cmd, capture_output=True, text=True, timeout=30)
                    
                    if notes_result.returncode == 0 and notes_result.stdout.strip():
                        notes_path = os.path.join(operator_folder_path, "helm-notes.txt")
                        with open(notes_path, "w", encoding="utf8") as f:
                            f.write(notes_result.stdout)
                        self._logger.info(f"✓ Saved Helm notes to: {notes_path}")
                        
                except subprocess.TimeoutExpired:
                    self._logger.warning(f"Timeout while collecting Helm information for {helm_release}")
                except FileNotFoundError:
                    self._logger.warning(f"Helm CLI not found. Please ensure 'helm' is installed and in PATH")
                except Exception as e:
                    self._logger.warning(f"Error collecting Helm values for {helm_release}: {e}")

            # Collect Configuration Files
            if len(operator_pods) == 0:
                self._logger.info(f"No Content Operator pods found")
                return

            for pod in operator_pods:

                pod_path = os.path.join(f"{operator_folder_path}", "pods", pod)
                if not os.path.exists(pod_path):
                    os.makedirs(pod_path)

                self._logger.info(f"Collecting information for Content Operator pod: {pod}")

                init_containers = operator_details["init_containers"]

                self.collect_pod_info(progress, operator_folder_path, pod, init_containers, "operator", operator_type)

            # Collect Ansible logs only for the Content operator (Ansible-based).
            # All other operators (AI Services, WDU, Model Gateway, CNPG, Redis) are
            # Go/Python-based and have no Ansible runner — skip for them.
            if operator_type == "content":
                self._logger.info(f"Collecting logs for FNCM Operator Ansible logs")
                path = os.path.join(
                    f"{operator_folder_path}",
                    f"logs"
                )
                if not os.path.exists(path):
                    os.makedirs(path)

                log_path = f'/logs/{operator_pods[0]}/ansible-operator/runner/fncm.ibm.com/v1/FNCMCluster/{self._namespace}/{self._cr_name}/artifacts'

                self._kube.copy_files_from_pod(pod_name=operator_pods[0], namespace=self._namespace,
                                               src_path=log_path,
                                               file_filter='*',
                                               dest_path=path)

                # Check if the logs folder is empty
                # if logs folder is empty, download the logs from the tmp folder
                if not os.listdir(path):
                    inprogressPath = os.path.join(
                        f"{path}",
                        f"inProgress"
                    )

                    if not os.path.exists(inprogressPath):
                        os.makedirs(inprogressPath)

                    self._logger.info(f"No completed Ansible logs found in /logs folder. Downloading the in progress logs from /tmp folder")

                    self._kube.copy_files_from_pod(pod_name=operator_pods[0], namespace=self._namespace,
                                                   src_path=f'/tmp/ansible-operator/runner/fncm.ibm.com/v1/FNCMCluster/{self._namespace}/{self._cr_name}/artifacts',
                                                   dest_path=inprogressPath,
                                                   file_filter=f'*')
            else:
                self._logger.info(f"Skipping Ansible logs collection for {operator_display_name} (not applicable)")

            self._logger.info(f"{operator_display_name} information collection completed.")

        except Exception as e:
            self._logger.info("Unable to retrieve Content Operator, caught %s Skipping...", e)

    # Function to collect environment variables
    def get_environment_variables(self, pod, folder_path, progress):
        try:
            self._logger.info(f"Collecting environment variables")
            command = ["printenv"]
            env_vars = self._kube.pod_exec(pod, self._namespace, command)
            local_path = os.path.join(
                f"{folder_path}", "environment_variables.txt"
            )
            with open(local_path, "w", encoding="utf8") as f:
                f.write(env_vars)

        except Exception as e:
            self._logger.info(
                "Unable to copy from pod, caught %s Skipping...", e
            )

    # Function to collect Product Version
    def get_component_version(self, pod, folder_path, progress):
        try:
            self._logger.info(f"Collecting component version for {pod}")
            command = ["cat", "/opt/ibm/version.txt"]
            version = self._kube.pod_exec(pod, self._namespace, command)
            local_path = os.path.join(
                f"{folder_path}", "version.txt"
            )
            with open(local_path, "w", encoding="utf8") as f:
                f.write(version)

        except Exception as e:
            self._logger.info(
                "Unable to copy from pod, caught %s Skipping...", e
            )

    # Function to collect Liberty Version
    def get_liberty_version(self, pod, folder_path, progress):
        try:
            self._logger.info(f"Collecting liberty version for {pod}")
            command = ["/opt/ibm/wlp/bin/server", "version"]
            version = self._kube.pod_exec(pod, self._namespace, command)
            local_path = os.path.join(
                f"{folder_path}", "liberty_version.txt"
            )
            with open(local_path, "w", encoding="utf8") as f:
                f.write(version)

        except Exception as e:
            self._logger.info(
                "Unable to copy from pod, caught %s Skipping...", e
            )

    # Function to collect jvm.options
    def get_jvm_options(self, pod, folder_path, progress):
        try:
            self._logger.info(f"Collecting jvm options for {pod}")
            command = ["cat", "/opt/ibm/wlp/usr/servers/defaultServer/jvm.options"]
            options = self._kube.pod_exec(pod, self._namespace, command)
            local_path = os.path.join(
                f"{folder_path}", "jvm_options.txt"
            )
            with open(local_path, "w", encoding="utf8") as f:
                f.write(options)

        except Exception as e:
            self._logger.info(
                "Unable to copy from pod, caught %s Skipping...", e
            )

    # Function to collect Java Version
    def get_java_version(self, pod, folder_path, progress):
        try:
            self._logger.info(f"Collecting IBM Java version for {pod}")
            command = ["java", "-version"]
            version = self._kube.pod_exec(pod, self._namespace, command)
            local_path = os.path.join(
                f"{folder_path}", "java_version.txt"
            )
            with open(local_path, "w", encoding="utf8") as f:
                f.write(version)

        except Exception as e:
            self._logger.info(
                "Unable to copy from pod, caught %s Skipping...", e
            )

    # Function to collect Python Version (for AI Services components)
    def get_python_version(self, pod, folder_path, progress):
        try:
            self._logger.info(f"Collecting Python version for {pod}")
            command = ["python3", "--version"]
            version = self._kube.pod_exec(pod, self._namespace, command)
            local_path = os.path.join(
                f"{folder_path}", "python_version.txt"
            )
            with open(local_path, "w", encoding="utf8") as f:
                f.write(version)

        except Exception as e:
            self._logger.info(
                "Unable to collect Python version, caught %s Skipping...", e
            )

    # Function to collect container logs directly (for AI Services components)
    def get_container_logs(self, pod, folder_path, progress):
        try:
            self._logger.info(f"Collecting container logs for {pod}")
            
            # Create logs folder if it doesn't exist
            logs_folder = os.path.join(folder_path, "logs")
            if not os.path.exists(logs_folder):
                os.makedirs(logs_folder)
            
            # Get logs from all containers in the pod
            container_logs = self._kube.get_pod_logs(pod, self._namespace)
            
            # Save logs for each container
            for container_name, logs in container_logs.items():
                log_file = os.path.join(logs_folder, f"{container_name}.log")
                with open(log_file, "w", encoding="utf8") as f:
                    f.write(logs)
                self._logger.info(f"Saved logs for container: {container_name}")

        except Exception as e:
            self._logger.info(
                "Unable to collect container logs, caught %s Skipping...", e
            )
