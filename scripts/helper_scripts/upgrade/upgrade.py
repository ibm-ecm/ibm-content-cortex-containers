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
import copy
import json
import os.path
import re
import shutil
from datetime import datetime
from pathlib import Path

import yaml
from kubernetes.client.exceptions import ApiException
from packaging.version import InvalidVersion, Version
from rich import print
from rich.panel import Panel
from rich.syntax import Syntax
from rich.text import Text
from time import sleep

from ..utilities import kubernetes_utilites as k
from ..utilities.prerequisites_utilites import zip_folder, write_yaml_to_file
from ..utilities.utilities import replace_namespace_in_file, create_tmp_folder, is_key_present, update_value_by_path, \
    find_keys_and_structures, delete_key_by_path
from ..generate.generate_metrics import GenerateMetrics


# Class to handle upgrade operator and deployment related functionalities
class Upgrade:
    # Operand CRs whose spec.version must follow the operator on upgrade.
    # "key" matches the version.toml section name; "label" is the display name.
    _OPERAND_CR_TYPES = (
        {"key": "model-gateway", "label": "Model Gateway", "group": "modelgateway.cpd.ibm.com",
         "version": "v1beta1", "plural": "modelgateway", "release_label": True},
        {"key": "redis", "label": "Redis", "group": "redis.ibm.com",
         "version": "v1", "plural": "rediscps", "release_label": False},
    )

    def __init__(self, console, setup=None, logger=None, silent=False, required_files=None, selected_license=None):
        self._logger = logger
        self._console = console
        self._silent = silent
        self._kube = k.KubernetesUtilities(logger)
        self._setup = setup
        self._namespace = self._setup.namespace
        self._cr_present = True
        self._ai_services_cr_present = True
        self._wdu_cr_present = True
        self._operator_present = True
        self._selected_license = selected_license

        # checking if content (FNCMCluster) custom resource exists
        cr_details = self._kube.get_deployment_cr(namespace=self._namespace, logger=self._logger)

        if not cr_details:
            self._cr_present = False
            self._logger.info(f"No FNCMCluster Custom Resource found in '{self._namespace}'.")

        # checking if AI Services (CCXAIServices) custom resource exists
        ai_cr_details = self._kube.get_ai_services_cr(namespace=self._namespace, logger=self._logger)
        if not ai_cr_details:
            self._ai_services_cr_present = False
            self._logger.info(f"No CCXAIServices Custom Resource found in '{self._namespace}'.")

        # checking if Enhanced Extraction (CCXWDUServices) custom resource exists
        wdu_cr_details = self._kube.get_wdu_cr(namespace=self._namespace, logger=self._logger)
        if not wdu_cr_details:
            self._wdu_cr_present = False
            self._logger.info(f"No CCXWDUServices Custom Resource found in '{self._namespace}'.")

        # checking if operator exists
        # Check for subscription regardless of platform (OLM can be used on both OCP and CNCF)
        self._subscription_details = self._kube.get_subscription(namespace=self._namespace)

        # Collect Operator details
        operator_deployment = "ibm-fncm-operator"
        self._operator_details = self._kube.get_operator_details(self._namespace, operator_deployment)
        if not self._operator_details:
            self._operator_present = False

        # Deployment Details
        self._deployment_details = {}

        # Version Details
        self._version_details = {}

        # Custom Resource Details
        self._cr_details = {}

        self._apps_v1_api = self._kube.apps_v1
        self._core_v1_api = self._kube.core_v1
        self._custom_api = self._kube.custom_api

        # Model Gateway / Redis operand CRs (upgraded by patching spec.version)
        self._target_operand_versions = {}
        self._operand_patches = []
        self._operand_updates_list = []
        self._operand_crs = self._detect_operand_crs()

        self.required_file_paths = {}
        for file in required_files:
            file_name = file.split("/")[-1]
            self.required_file_paths[file_name] = file

        # Tmp File paths for the resources
        create_tmp_folder()
        modified_files = [
            "cluster_role_binding.yaml",
            "catalogsource.yaml",
            "operator_group.yaml",
            "subscription.yaml",
            "operator.yaml"
        ]
        self.tmp_file_paths = {}
        for file in modified_files:
            self.tmp_file_paths[file] = os.path.join(os.getcwd(), ".tmp", file)

        self._download_location = os.path.join(os.getcwd(), "CCxUpgrade", self._namespace)
        self._cr_template_save_location = os.path.join(os.getcwd(), "CCxUpgrade", self._namespace, "CustomResources")
        self._current_cr_template_save_location = ""
        self._updated_cr_template_save_location = ""
        self._updated_ai_cr_template_save_location = ""
        self._updated_wdu_cr_template_save_location = ""
        self._networkwork_policy_save_location = os.path.join(os.getcwd(), "CCxUpgrade", self._namespace, "NetworkPolicies")
        self._networkwork_policy_ingress_save_location= os.path.join(self._networkwork_policy_save_location, "Ingress")
        self._networkwork_policy_egress_save_location = os.path.join(self._networkwork_policy_save_location, "Egress")
        self._metrics_save_location = os.path.join(os.getcwd(), "CCxUpgrade", self._namespace, "Metrics")

        if "catalogType" in self._operator_details:
            self._catalog_type = self._operator_details["catalogType"]

            if self._operator_details["catalogType"] != "Private":
                self._catalog_namespace = "openshift-marketplace"
            else:
                self._catalog_namespace = self._namespace
        else:
            self._catalog_type = "Private"
            self._catalog_namespace = self._namespace

        # Determine deployment type based on catalog type (not platform)
        # Helm is the default for both OCP and CNCF platforms
        if self._catalog_type != "Private":
            # Global catalog indicates OLM deployment
            self._deployment_type = "olm"
            self._task_numbers = {
                "UpgradeSetup": 3,
                "Upgrade": 4,
            }
            if "type" in self._operator_details:
                if self._operator_details["type"] == "YAML":
                    self._remove_yaml = True
                    self._task_numbers["CleanYaml"] = 3
                else:
                    self._remove_yaml = False
            else:
                self._remove_yaml = False
        else:
            # Private catalog or Helm deployment
            self._deployment_type = "helm"
            self._remove_yaml = False
            self._task_numbers = {
                "UpgradeSetup": 4,
                "Upgrade": 3,
            }

        self._updates_list = []
        self._ai_updates_list = []
        self._wdu_updates_list = []

    def _detect_operand_crs(self) -> list:
        """
        List the Model Gateway and Redis CRs present in the namespace.

        A missing CRD (404/405) simply means that operand is not installed.

        Returns:
            List of dicts: the _OPERAND_CR_TYPES entry plus "name" and "cr".
        """
        found = []
        if not self._custom_api:
            return found
        for op_type in self._OPERAND_CR_TYPES:
            try:
                items = self._custom_api.list_namespaced_custom_object(
                    group=op_type["group"], version=op_type["version"],
                    namespace=self._namespace, plural=op_type["plural"],
                ).get("items", [])
            except ApiException as e:
                if e.status not in (404, 405):
                    self._logger.warning(
                        f"Could not list {op_type['label']} CRs (status={e.status}): {e.reason}")
                continue
            except Exception as e:
                self._logger.warning(f"Could not list {op_type['label']} CRs: {e}")
                continue
            for item in items:
                found.append({**op_type, "name": item["metadata"]["name"], "cr": item})
                self._logger.info(
                    f"Found {op_type['label']} CR '{item['metadata']['name']}' in '{self._namespace}'.")
        return found

    @property
    def operand_crs_present(self) -> bool:
        return bool(self._operand_crs)

    @property
    def operand_crs(self) -> list:
        return self._operand_crs

    @property
    def operand_updates_list(self) -> list:
        return self._operand_updates_list

    @property
    def target_operand_versions(self) -> dict:
        return self._target_operand_versions

    @target_operand_versions.setter
    def target_operand_versions(self, value: dict):
        self._target_operand_versions = value or {}

    @property
    def download_location(self):
        return self._download_location

    @property
    def cr_template_save_location(self):
        return self._cr_template_save_location

    @property
    def current_cr_template_save_location(self):
        return self._current_cr_template_save_location

    @property
    def updated_cr_template_save_location(self):
        return self._updated_cr_template_save_location

    @property
    def updated_ai_cr_template_save_location(self):
        return self._updated_ai_cr_template_save_location

    @property
    def updated_wdu_cr_template_save_location(self):
        return self._updated_wdu_cr_template_save_location

    @property
    def wdu_cr_present(self):
        return self._wdu_cr_present

    @property
    def wdu_updates_list(self):
        return self._wdu_updates_list

    @property
    def cr_present(self):
        return self._cr_present

    @property
    def ai_services_cr_present(self):
        return self._ai_services_cr_present

    @property
    def updates_list(self):
        return self._updates_list

    @property
    def ai_updates_list(self):
        return self._ai_updates_list

    @property
    def deployment_details(self):
        return self._deployment_details

    @deployment_details.setter
    def deployment_details(self, value):
        self._deployment_details = value

    @property
    def version_details(self):
        return self._version_details

    @version_details.setter
    def version_details(self, value):
        self._version_details = value

    @property
    def remove_yaml(self):
        return self._remove_yaml

    @property
    def task_numbers(self):
        return self._task_numbers

    @property
    def deployment_type(self):
        return self._deployment_type

    @property
    def operator_details(self):
        return self._operator_details

    @property
    def catalog_namespace(self):
        return self._catalog_namespace

    @catalog_namespace.setter
    def catalog_namespace(self, value):
        self._catalog_namespace = value

    @property
    def catalog_type(self):
        return self._catalog_type

    @catalog_type.setter
    def catalog_type(self, value):
        self._catalog_type = value

    @property
    def selected_license(self):
        return self._selected_license

    @selected_license.setter
    def selected_license(self, value):
        self._selected_license = value
        self._logger.info(f"License model updated to: {value}")

    # Function to remove yaml style deployment
    def remove_yaml_deployment(self, progress, task):
        # Number of tasks = 4
        SLEEP_TIMER = 5
        if "role" not in self._operator_details:
            role = None
        else:
            if self._operator_details["role"]:
                role = self._operator_details["role"]
            else:
                role = None

        if "rolebinding" not in self._operator_details:
            rolebinding = None
        else:
            if self._operator_details["rolebinding"]:
                rolebinding = self._operator_details["rolebinding"]
            else:
                rolebinding = None

        if "service_account" not in self._operator_details:
            service_account = None
        else:
            if self._operator_details["service_account"]:
                service_account = self._operator_details["service_account"]
            else:
                service_account = None

        progress.log(Panel.fit("Starting IBM Content Cortex Operator YAML Deployment Cleanup", style="cyan"))
        progress.log()
        self._logger.info(f"Starting clean-up of FNCM Operator YAML Deployment.")
        try:
            progress.log()
            progress.log("Deleting Operator Deployment...")
            self._logger.info(f"Deleting Operator deployment.")
            self._kube.delete_operator_deployment(namespace=self._namespace)
            sleep(SLEEP_TIMER)
            progress.advance(task)

            progress.log()
            progress.log("Deleting Operator RoleBinding...")
            self._logger.info(f"Deleting Operator role-binding.")
            if rolebinding:
                self._kube.delete_role_binding(namespace=self._namespace, name=rolebinding)
            else:
                progress.log()
                progress.log(Panel.fit("Rolebinding not found", style="bold red"))
                self._logger.info(f"Rolebinding: {rolebinding} not found.")
            sleep(SLEEP_TIMER)
            progress.advance(task)

            progress.log()
            progress.log("Deleting Operator Role...")
            self._logger.info(f"Deleting Operator role.")
            if role:
                self._kube.delete_role(namespace=self._namespace, name=role)
            else:
                progress.log()
                progress.log(Panel.fit("Role not found", style="bold red"))
                self._logger.info(f"Role: {role} not found.")
            sleep(SLEEP_TIMER)
            progress.advance(task)

            progress.log()
            progress.log("Deleting Operator Service Account...")
            self._logger.info(f"Deleting Operator service account.")
            if service_account:
                self._kube.delete_service_account(namespace=self._namespace, name=service_account)
            else:
                progress.log()
                progress.log(Panel.fit("Service Account not found", style="bold red"))
                self._logger.info(f"Service Account: {service_account} not found.")
            sleep(SLEEP_TIMER)
            progress.advance(task)

            progress.log(Panel.fit("IBM Content Cortex Operator YAML Deployment Cleanup Completed", style="bold green"))
            progress.log()
            self._logger.info(f"Completed clean up of FNCM Operator YAML Deployment")

        except Exception as e:
            progress.log(Text(f"Error occurred while removing the resources: {e}", style="bold red"))
            self._logger.info(f"Error occurred while removing the resources: {e}")

    def apply_cncf(self, progress, task):
        try:
            # Number of Tasks = 4
            progress.log(Panel.fit("Starting CRD and Permission Upgrade", style="cyan"))
            progress.log()
            self._logger.info(f"Starting CRD and Permission Upgrade")

            # Apply the CRD
            progress.log(f"Applying/Patching Custom Resource Definition")
            progress.log()
            self._logger.info(f"Applying/Patching Custom Resource Definition")
            self._kube.apply_cluster_resource_files(
                resource_file=self.required_file_paths["fncm_v1_fncm_crd.yaml"],
                resource_type="Custom Resource Definition")
            progress.update(task, advance=1)

            # Apply the Cluster Role
            progress.log(f"Applying/Patching Cluster Role")
            progress.log()
            self._logger.info(f"Applying/Patching Custom Role")
            self._kube.apply_cluster_resource_files(
                resource_file=self.required_file_paths["service_account.yaml"],
                resource_type="Service Account", namespace=self._setup.namespace)
            progress.update(task, advance=1)

            # Apply the Role
            progress.log(f"Applying/Patching Role")
            progress.log()
            self._logger.info(f"Applying/Patching Role")
            self._kube.apply_cluster_resource_files(
                resource_file=self.required_file_paths["role.yaml"], resource_type="Role",
                namespace=self._setup.namespace)
            progress.update(task, advance=1)

            # Apply the Role Binding
            progress.log(f"Applying/Patching Role Binding")
            progress.log()
            self._logger.info(f"Applying/Patching Role Binding")
            self._kube.apply_role_binding(
                namespace=self._setup.namespace, resource_file=self.required_file_paths["role_binding.yaml"])
            progress.update(task, advance=1)

            progress.log(Panel.fit("CRD and Permission Upgrade Completed", style="bold green"))
            progress.log()
            self._logger.info(f"CRD and Permission Upgrade Completed")
        except Exception as e:
            progress.log(Text(f"Error occurred while applying the resources: {e}", style="bold red"))
            self._logger.info(f"Error occurred while applying the resources: {e}")

    def apply_olm(self, progress, task):
        # Number of tasks = 3
        try:
            progress.log(Panel.fit("Starting OLM Upgrade", style="cyan"))
            progress.log()
            self._logger.info(f"Starting OLM Upgrade")
            if self._catalog_type == "Private":
                self._catalog_namespace = self._namespace
                progress.log(f"Using private catalog namespace: {self._catalog_namespace}")
                progress.log()
                self._logger.info(f"Using private catalog namespace: {self._catalog_namespace}")

            else:
                progress.log(f"Using global catalog namespace (GCN): {self._catalog_namespace}")
                progress.log()
                self._logger.info(f"Using global catalog namespace (GCN): {self._catalog_namespace}")
            replace_namespace_in_file(project_name=self._catalog_namespace,
                                      input_file=self.required_file_paths["catalogsource.yaml"],
                                      output_file=self.tmp_file_paths["catalogsource.yaml"],
                                      resource_type="catalog source")

            progress.log(f"Applying/Patching Catalog Source")
            progress.log()
            self._logger.info(f"Applying/Patching Catalog Source")

            self._kube.apply_cluster_resource_files(
                resource_file=self.tmp_file_paths["catalogsource.yaml"],
                namespace=self._catalog_namespace, resource_type="Catalog Source")
            progress.update(task, advance=1)

            retries = 0
            catalogsource_name = "ibm-fncm-operator-catalog"
            progress.log(f"Waiting for IBM Content Cortex Operator Catalog Pod to start")
            progress.log()
            self._logger.info(f"Waiting for IBM Content Cortex Operator Catalog Pod to start")
            while retries < 80:
                catalog_ready = self._kube.check_catalogsource_rollout_status(catalogsource_name,
                                                                              self._catalog_namespace)

                if catalog_ready:
                    progress.log(
                        Text(f"IBM Content Cortex Operator Catalog Pod is running.", style="bold green"))
                    progress.log()
                    break
                else:
                    retries = retries + 1
                    progress.log(f"IBM Content Cortex Operator deployment in progress ({retries + 1}/40) ")
                    progress.log()
                    sleep(5)

            if retries == 80:
                progress.log(Text("Timeout Waiting for IBM Content Cortex Operator Catalog pod to start",
                                  style="bold red"))
                progress.log()

                progress.log("Please check the status of Pod by issuing the below command:")
                progress.log()
                progress.log(Syntax(
                    f"kubectl describe pod $(kubectl get pod -n {self._catalog_namespace} | grep ibm-fncm-operator-catalog | awk '{{print $1}}') -n ${self._catalog_namespace}",
                    "bash"))

            progress.update(task, advance=1)

            # Collect Operator Group
            self._logger.info(f"Creating operator group.")
            operator_group = self._kube.get_operator_group(self._namespace)
            if operator_group:
                progress.log(f"Operator Group already exists")
                progress.log()
                self._logger.info(f"Operator Group already exists")
            else:
                progress.log("Applying/Patching Operator Group")
                progress.log()
                self._logger.info(f"Applying/Patching Operator Group")
                replace_namespace_in_file(project_name=self._namespace,
                                          input_file=self.required_file_paths["operator_group.yaml"],
                                          output_file=self.tmp_file_paths["operator_group.yaml"],
                                          resource_type="operator group")

                self._kube.apply_cluster_resource_files(
                    resource_file=self.tmp_file_paths["operator_group.yaml"],
                    namespace=self._namespace,
                    resource_type="Operator Group")
            progress.update(task, advance=1)

            progress.log(Panel.fit("OLM Installation Completed", style="bold green"))
            progress.log()
            self._logger.info(f"OLM Installation Completed")
        except Exception as e:
            progress.log(Text(f"Error occurred while applying the resources: {e}", style="bold red"))
            self._logger.info(f"Error occurred while applying the resources: {e}")

    def wait_for_operator(self, progress, task):
        try:
            # Initialize attempts counter
            # Number of tasks = 1
            attempts = 0
            retries = 0
            deployment_name = self._operator_details["deployment"]
            progress.log(f"Checking rollout status of IBM Content Cortex Content Management Operator deployment")
            progress.log()
            self._logger.info(f"Checking rollout status of IBM Content Cortex Content Management Operator deployment")
            while retries < 40:

                updated = self._kube.check_deployment_rollout_status(deployment_name, self._namespace)

                if updated:
                    progress.log(
                        Text(f"IBM Content Cortex Operator Pod is running.", style="bold green"))
                    progress.log()
                    self._logger.info(f"IBM Content Cortex Operator Pod is running.")
                    progress.update(task, advance=1)
                    break
                else:
                    retries = retries + 1
                    progress.log(f"IBM Content Cortex Content Management Operator upgrade in progress ({retries + 1}/40) ")
                    progress.log()
                    sleep(15)

            if retries == 40:
                progress.log(Text("Timeout Waiting for IBM Content Cortex Operator pod to start",
                                  style="bold red"))
                progress.log()
                self._logger.info(f"Timeout Waiting for IBM Content Cortex Operator pod to start")

                progress.log("Please check the status of Pod by issuing the below command:")
                progress.log()
                progress.log(Syntax(
                    f"kubectl describe pod $(kubectl get pods -n {self._namespace} -l 'name=ibm-fncm-operator' | awk '{{print $1}}') -n {self._namespace}",
                    "bash"))
                exit()

            progress.log(Panel.fit("IBM Content Cortex Operator Upgrade Completed", style="bold green"))
            progress.update(task, advance=1)
        except Exception as e:
            progress.log(Text(f"Error occurred while applying the resources: {e}", style="bold red"))
            progress.log()
            self._logger.info(f"Error occurred while waiting for the operator: {e}")

    def upgrade_operator_olm(self, progress, task):
        # Number of tasks = 2

        progress.log(Panel.fit("Starting IBM Content Cortex Operator Upgrade", style="cyan"))
        progress.log()
        self._logger.info(f"Starting IBM Content Cortex Operator Upgrade")

        progress.log(f"Scaling down older operator pod before upgrading")
        progress.log()
        self._logger.info(f"Scaling down older operator pod prior to the upgrade")

        # Scale down older operator pod before upgrading
        # If moving from Yaml deployment, the deployment will not exist
        if not self.remove_yaml:
            operator_deployment = self._operator_details["deployment"]
            self._kube.scale_operator_deployment(namespace=self._namespace, deployment_name=operator_deployment,
                                                 scale="down")

        progress.log(f"Applying/Patching Subscription")
        progress.log()
        self._logger.info(f"Applying/Patching the subscription")

        if self._catalog_type == "Private":
            replace_namespace_in_file(project_name=self._namespace,
                                      input_file=self.required_file_paths["subscription.yaml"],
                                      output_file=self.tmp_file_paths["subscription.yaml"],
                                      resource_type="subscription",
                                      private=True)
            progress.log(f"Using private catalog namespace: {self._namespace}")
            progress.log()
            self._logger.info(f"Using private catalog namespace: {self._namespace}")
            progress.update(task, advance=1)
        else:
            replace_namespace_in_file(project_name=self._namespace,
                                      input_file=self.required_file_paths["subscription.yaml"],
                                      output_file=self.tmp_file_paths["subscription.yaml"],
                                      resource_type="subscription")
            progress.log(f"Using global catalog namespace (GCN): {self._catalog_namespace}")
            self._logger.info(f"Using global catalog namespace (GCN): {self._catalog_namespace}")
            progress.update(task, advance=1)

        self._logger.info(f"Applying the custom resource files")
        self._kube.apply_cluster_resource_files(
            resource_file=self.tmp_file_paths["subscription.yaml"],
            namespace=self._namespace,
            resource_type="Subscription")

        progress.update(task, advance=1)

        self.wait_for_operator(progress, task)

    # Function to install operator on CNCF
    def upgrade_operator_cncf(self, progress, task):
        # Number of tasks = 2
        progress.log(Panel.fit("Starting IBM Content Cortex Operator Upgrade", style="cyan"))
        progress.log()
        self._logger.info(f"Starting IBM Content Cortex Operator Upgrade")

        shutil.copy(self.required_file_paths["operator.yaml"], self.tmp_file_paths["operator.yaml"])
        with open(self.tmp_file_paths["operator.yaml"], 'r') as file:
            content = file.read()

        progress.log("Setting license acceptance to 'accept' in the operator file")
        progress.log()
        self._logger.info(f"Setting license acceptance to 'accept' in the operator file")

        # Update the 'fncm_license' value to 'accept'
        content = re.sub(r'fncm_license:\n  value:.*', 'fncm_license:\n  value: accept', content)

        # Write the modified content back to the temporary operator file
        with open(self.tmp_file_paths["operator.yaml"], 'w') as file:
            file.write(content)

        with open(self.tmp_file_paths["operator.yaml"], 'r') as file:
            content = file.read()
        registry_in_file = "icr.io"

        if self._setup.private_registry_valid:
            progress.log("IBM Content Cortex Content Management Operator is being upgraded using a private registry")
            progress.log()
            self._logger.info(f"IBM Content Cortex Content Management Operator is being upgraded using a private registry")
            pattern = re.compile(re.escape(registry_in_file) + r'\b')
            replacement = self._setup.private_registry_full_server
            content = pattern.sub(replacement, content)

            # Write the modified content back to the temporary operator file
            with open(self.tmp_file_paths["operator.yaml"], 'w') as file:
                file.write(content)
        else:
            progress.log("IBM Content Cortex Content Management Operator is being upgraded using the IBM Entitlement Registry")
            progress.log()
            self._logger.info(f"IBM Content Cortex Content Management Operator is being upgraded using the IBM Entitlement Registry")
            if self._setup.runtime_mode == "dev":
                progress.log("Using dev registry for IBM Content Cortex Content Management Operator upgrade")
                progress.log()
                self._logger.info(f"Using dev registry for IBM Content Cortex Content Management Operator upgrade")
                pattern = re.compile(re.escape(registry_in_file + '/cpopen') + r'\b')
                replacement = "preprod.icr.io" + '/cp'
                content = pattern.sub(replacement, content)

                # Write the modified content back to the temporary operator file
                with open(self.tmp_file_paths["operator.yaml"], 'w') as file:
                    file.write(content)

        progress.log(f"Applying/Patching IBM Content Cortex Operator Deployment")
        progress.log()
        self._logger.info(f"Applying/Patching IBM Content Cortex Operator Deployment")

        self._kube.apply_cluster_resource_files(
            resource_file=self.tmp_file_paths["operator.yaml"], resource_type="Deployment",
            namespace=self._namespace)

        progress.update(task, advance=1)

        self.wait_for_operator(progress, task)

    def convert_keys_to_camel_case(self, obj):
        KEYS_TO_REMOVE = {
            "status",
            "managedFields",
            "creationTimestamp",
            "ownerReferences",
        }

        def snake_to_camel(snake_str):
            components = snake_str.lstrip('_').split('_') 
            return components[0] + ''.join(x.title() for x in components[1:])

        if isinstance(obj, dict):
            new_dict = {}
            for k, v in obj.items():
                key_no_underscore = k.lstrip('_')
                camel_key = snake_to_camel(key_no_underscore)

                if camel_key in KEYS_TO_REMOVE or v is None:
                    continue

                new_dict[camel_key] = self.convert_keys_to_camel_case(v)
            return new_dict
        elif isinstance(obj, list):
            return [self.convert_keys_to_camel_case(i) for i in obj if i is not None]
        else:
            return obj

    def clean_networkpolicies(self, network_policy_path):
        np_files = list(Path(network_policy_path).glob("*.yaml")) + list(Path(network_policy_path).glob("*.yml"))
        for file in np_files:
            with open(file, 'r') as f:
                data = yaml.safe_load(f)
            np_case_converted = self.convert_keys_to_camel_case(data)
                            # Remove unused sections from the CR
            remove_fields = ["creationTimestamp",
                                "generation",
                                "resourceVersion",
                                "uid",
                                "managedFields"]
            for field in remove_fields:
                if field in np_case_converted["metadata"].keys():
                    del np_case_converted["metadata"][field]
            if "annotations" in np_case_converted["metadata"].keys():
                if 'kubectl.kubernetes.io/last-applied-configuration' in np_case_converted["metadata"]["annotations"]:
                    del np_case_converted["metadata"]["annotations"]['kubectl.kubernetes.io/last-applied-configuration']
                if not np_case_converted["metadata"]["annotations"]:
                    del np_case_converted["metadata"]["annotations"]
            with open(file, 'w') as f:
                yaml.safe_dump(np_case_converted, f, default_flow_style=False, sort_keys=False)

    def collect_network_policy_info(self):
        resource_type_dict = self._kube.list_namespace_resources(console=self._console,
                                                               namespace=self._namespace,
                                                               platform=self._setup.platform,
                                                               filter=self._cr_details["name"])
        
        if len(resource_type_dict["network_policy"]) == 0:
            self._logger.info("There exists no network policy managed by the operator")
            return False
        
        # Create folder for network policies if it does not exist
        self._networkwork_policy_save_location = os.path.join(os.getcwd(), "CCxUpgrade", self._namespace, "NetworkPolicies")
        if not os.path.exists(self._networkwork_policy_save_location):
            os.makedirs(self._networkwork_policy_save_location)

        if not os.path.exists(self._networkwork_policy_ingress_save_location):
            os.makedirs(self._networkwork_policy_ingress_save_location)

        if not os.path.exists(self._networkwork_policy_egress_save_location):
            os.makedirs(self._networkwork_policy_egress_save_location)

        try:
            self._logger.info("Starting Network Policy Information Collection")
            for network_policy in resource_type_dict["network_policy"]:
                self._logger.info(f"Collecting network policy {network_policy}")
                if "ingress" in network_policy:
                    path = os.path.join(
                    f"{self._networkwork_policy_ingress_save_location}",
                    f"{network_policy}.yaml")
                else:
                    path = os.path.join(
                        f"{self._networkwork_policy_egress_save_location}",
                        f"{network_policy}.yaml")
                if os.path.isfile(path):
                    self._logger.info("Network Policy file already exists.")
                else:
                    network_policy_response = self._kube.describe_network_policy(network_policy, self._namespace)
                    write_yaml_to_file(network_policy_response, path)
            self.clean_networkpolicies(self._networkwork_policy_ingress_save_location)
            self.clean_networkpolicies(self._networkwork_policy_egress_save_location)

            self._logger.info("Network Policies have been downloaded")
            self._updates_list.append("Network Policies downloaded")
            return True
                
        except Exception as e:
            self._logger.info("Unable to retrieve network policies, caught %s Skipping...", e)

    def update_network_policy(self, progress):
        resource_type_dict = self._kube.resource_type_dict
        try:
            progress.log()
            progress.log(Panel.fit("Starting Network Policy Patch", style="cyan"))
            progress.log()
            self._logger.info(f"Starting Network Policy Patch")

            for network_policy in resource_type_dict["network_policy"]:
                self._kube.remove_network_policy_owner_reference(progress= progress,network_policy_name= network_policy,namespace= self._namespace)
            if resource_type_dict["network_policy"] :
                progress.log(Panel.fit("Network Policy Information Collection Completed", style="bold green"))
                progress.log(Panel.fit("Owner references for existing Network policy has been removed", style="bold green"))
                progress.log()
                self._logger.info(f"All network policy information is collected and owner references for existing network policies have been removed.")
            else:
                progress.log(Panel.fit("There exists no network policy managed by the IBM Content Cortex Operator", style="bold green"))
                progress.log()
                self._logger.info(f"There exists no network policy managed by the IBM Content Cortex Operator")
        except Exception as e:
            self._logger.info("Unable to retrieve network policies, caught %s Skipping...", e)
            self._logger.info(f"An error occured while retrieving the network policies: {e}")

    def remove_custom_ssl_secrets(self, progress):
        resource_type_dict = self._kube.resource_type_dict
        try:

            cr_name = self._cr_details["name"]

            secrets = [
                f"{cr_name}-fncm-custom-ssl-secret",
                f"{cr_name}-ban-custom-ssl-secret"
            ]

            if 'secret' in resource_type_dict:
                progress.log()
                progress.log(Panel.fit("Starting Custom SSL Certificates Patch", style="cyan"))
                progress.log()
                self._logger.info(f"Patching custom ssl certificates")
                for secret in secrets:
                    if secret in resource_type_dict["secret"]:
                        self._kube.delete_secret(namespace=self._namespace, name=secret )
                        progress.log(f"Secret '{secret}' patched successfully.")
                        progress.log()
                        self._logger.info(f"Secret '{secret}' patched successfully.")
                
                progress.log(Panel.fit("Custom SSL Certificates Patch Completed", style="bold green"))
                progress.log()
                self._logger.info(f"Completed patching of custom ssl certificates")
        
        except Exception as e:
            self._logger.info(f"Unable to retrieve secrets: {e}")
        


    # Function to update certain CR parameters , used in the upgrade script
    def update_cr_values(self):
        """
        Updates the current Custom Resource (CR) values based on the Full Custom Resource Template.

        This function reads the Full Custom Resource Template and updates the current CR with the latest values.
        It handles various aspects such as release, appVersion, image tags, resource requests and limits,
        and initialization/verification fields.

        Parameters:
        self (object): An instance of the class containing necessary attributes and methods.

        Returns:
        tuple: A tuple containing the updated CR details and a list of updates made.
        """
        try:
            self._logger.info(f"Updating parameters in the current CR with latest values")
            cr_details = self._current_cr.copy()
            # Support both old and new CR template filenames for backward compatibility
            if "ibm_content_full_cr.yaml" in self.required_file_paths:
                fc_template_cr = self.required_file_paths["ibm_content_full_cr.yaml"]
            else:
                fc_template_cr = self.required_file_paths["ibm_fncm_cr_production_FC_content.yaml"]
            update_list = []

            try:
                # Get the Full Custom Resource Template for updated release
                self._logger.info(f"Gettin full CR template for the current release")
                with open(fc_template_cr, 'r') as yaml_file:
                    fc_template_cr_details = yaml.safe_load(yaml_file)
            except Exception as e:
                self._logger.exception('Unable to load Full Custom Resource Template', e)

            # TODO: Check for "int" type resource values and update to string
            # Update release
            self._logger.info(f"Updating release label")
            if is_key_present(dictionary=cr_details, key="release"):
                release = fc_template_cr_details["metadata"]["labels"][
                    "release"]
                cr_details["metadata"]["labels"]["release"] = release
                update_list.append(f"Updated release label to {release}")

            # Update AppVersion
            self._logger.info(f"Updating release appVersion and license")
            if is_key_present(dictionary=cr_details, key="appVersion"):
                if cr_details["spec"]["appVersion"] == "21.0.3":
                    cr_details["spec"]["license"] = {}
                    cr_details["spec"]["license"]["accept"] = True
                    update_list.append("Updated license field to new format")
                app_version = fc_template_cr_details["spec"]["appVersion"]
                cr_details["spec"]["appVersion"] = app_version
                update_list.append(f"Updated appVersion to {app_version}")

            # Remove the image tags if present in the CR
            self._logger.info(f"Removing image tags")
            if is_key_present(cr_details, "tag"):
                key_results = find_keys_and_structures(dictionary=cr_details, key="tag")
                self._logger.info(key_results)
                for nested_structure, path, key in key_results:
                    try:
                        delete_key_by_path(cr_details, path, key, logger=self._logger)
                    except KeyError as e:
                        self._logger.info(e)
                update_list.append("Removed older tag")
            
            # Check if component boolean list exists 
            self._logger.info(f"Updating component list")
            if not is_key_present(cr_details, key="content_optional_components"):
                self._logger.info("No content_optional_components found in custom resource file")
                # Copy entire component boolean structure 
                component_boolean = fc_template_cr_details['spec']["content_optional_components"].copy()
                self._logger.info("Add new structure and updating all components to false")
                # Update boolean list to false
                component_list = ['cpe', 'graphql', "cmis", "css", "es", "tm", "ban", "iccsap", "ier", "ccxmo"]
                for component in component_list:
                    component_boolean[component] = False

                cr_details["spec"]["content_optional_components"] = component_boolean
            else:
                # If content_optional_components exists, ensure all new components from template are present
                self._logger.info("Checking for missing components in existing content_optional_components")
                template_components = fc_template_cr_details['spec']["content_optional_components"]
                existing_components = cr_details["spec"]["content_optional_components"]
                
                # Add any missing components with default value of False
                for component_name, component_value in template_components.items():
                    if component_name not in existing_components:
                        existing_components[component_name] = False
                        update_list.append(f"Added new optional component '{component_name}' with default value: false")
                        self._logger.info(f"Added missing component '{component_name}' with default value: false")

            # Convert pattern into boolean list
            if is_key_present(cr_details, key="sc_deployment_patterns"):
                self._logger.info("Converting deployment pattern")
                if cr_details["spec"]["shared_configuration"]["sc_deployment_patterns"].lower() == "content":
                    component_list = ['cpe', 'graphql', "ban"]
                    for component in component_list:
                        cr_details["spec"]["content_optional_components"][component] = True
                    cr_details["spec"]["shared_configuration"].pop("sc_deployment_patterns")
                update_list.append("Updated content pattern to new format")
            
            # Convert optional component list to boolean list 
            if is_key_present(cr_details, key="sc_optional_components"):
                self._logger.info("Converting optional component list")
                component_string = cr_details["spec"]["shared_configuration"]["sc_optional_components"]
                # Split string into list 
                component_list = component_string.split(",")
                for component in component_list:
                    if component in cr_details["spec"]["content_optional_components"]:
                        cr_details["spec"]["content_optional_components"][component] = True
                cr_details["spec"]["shared_configuration"].pop("sc_optional_components")
                update_list.append("Updated optional components to new format")
                

            # Update resource requests and limits
            # TODO: Make sure limits are higher than currently listed
            self._logger.info(f"Updated component resource requests and limits")
            if is_key_present(cr_details, key="requests") and is_key_present(cr_details, key="limits"):
                update_list.append("Updated component resource requests and limits")
                resources_results = find_keys_and_structures(dictionary=cr_details, key="requests")
                for nested_structure, path, key in resources_results:
                    try:
                        update_value_by_path(dictionary1=cr_details, path=path,
                                             dictionary2=fc_template_cr_details,
                                             requests=True, logger=self._logger)
                    except KeyError as e:
                        self._logger.info(e)
                    except Exception as e:
                        self._logger.info(e)

                limits_results = find_keys_and_structures(dictionary=cr_details, key="limits")
                for nested_structure, path, key in limits_results:
                    try:
                        update_value_by_path(dictionary1=cr_details, path=path,
                                             dictionary2=fc_template_cr_details,
                                             limits=True, logger=self._logger)
                    except KeyError as e:
                        self._logger.info(e)
            try:
                if self._version_details["version"] == "5.7.0" and is_key_present(cr_details, key="sc_restricted_internet_access"):
                    if cr_details["spec"]["shared_configuration"]["sc_egress_configuration"]["sc_restricted_internet_access"]:
                        update_list.append("Enabled sc_generate_sample_network_policies")
                        cr_details["spec"]["shared_configuration"]["sc_generate_sample_network_policies"] = True
            except Exception as e:
                self._logger.exception(
                    f"Exception while enabling sc_generate_sample_network_policies", e)

            # Disable init and verify
            # Takes into account the OLM and script format
            self._logger.info(f"Disabling initialization and verification")
            try:
                if is_key_present(cr_details, key="olm_sc_content_initialization"):
                    update_list.append("Disabled Content Initialization")
                    cr_details["spec"]["shared_configuration"]["olm_sc_content_initialization"] = False
                elif is_key_present(cr_details, key="sc_content_initialization"):
                    cr_details["spec"]["shared_configuration"]["sc_content_initialization"] = False
                    update_list.append("Disabled Content Initialization")

                if is_key_present(cr_details, key="olm_sc_content_verification"):
                    cr_details["spec"]["shared_configuration"]["olm_sc_content_verification"] = False
                    update_list.append("Disabled Content Verification")
                elif is_key_present(cr_details, key="sc_content_verification"):
                    cr_details["spec"]["shared_configuration"]["sc_content_verification"] = False
                    update_list.append("Disabled Content Verification")

                if not is_key_present(cr_details, key="scim_configuration"):
                    if is_key_present(cr_details, key="initialize_configuration"):
                        cr_details["spec"].pop("initialize_configuration")
                        update_list.append("Removed initialize_configuration section")
                if is_key_present(cr_details, key="verify_configuration"):
                    cr_details["spec"].pop("verify_configuration")
                    update_list.append("Removed verify_configuration section")

            except Exception as e:
                self._logger.exception(
                    "Exception while updating the initialization and verification fields and sections", e)

            # Removing the existing resource version and uid
            self._logger.info(f"Removing exisitng status field")
            if is_key_present(cr_details, key="status"):
                update_list.append("Removed status field")
                cr_details.pop("status")

            # Update license model if provided
            if self._selected_license:
                self._logger.info(f"Updating license model to: {self._selected_license}")
                if "shared_configuration" in cr_details["spec"]:
                    cr_details["spec"]["shared_configuration"]["sc_fncm_license_model"] = self._selected_license
                    update_list.append(f"Updated license model to {self._selected_license}")
                    self._logger.info(f"License model updated successfully")
                else:
                    self._logger.warning("shared_configuration not found in CR, cannot update license model")

            return cr_details, update_list

        except Exception as e:
            self._logger.exception("Exception while updating Custom Resource fields and sections", e)
            return {}

    # Function to prepare the upgrade CR and save it in the .tmp folder
    def prepare_upgrade_cr(self):
        """
        Prepare upgrade CRs for content, AI Services and/or Enhanced Extraction (WDU) deployments.

        Downloads the current deployed CR(s), backs up any existing CCxUpgrade
        folder, generates updated CR files with target version/license values,
        and generates usage metering metrics (content only).

        Handles three deployment scenarios:
        - Content only (FNCMCluster present, CCXAIServices absent)
        - AI Services only (CCXAIServices present, FNCMCluster absent)
        - Combined (both CRs present)

        Returns:
            None
        """
        self._logger.info("Preparing for upgrade")

        # ── Determine target upgrade_version (needed for file names) ─────────
        # Prefer the content CR details if present; fall back to version_details.
        upgrade_version = self._version_details["version"].replace(".", "")

        # ── Fetch content CR (if present) ────────────────────────────────────
        if self._cr_present:
            self._current_cr = self._kube.get_deployment_cr(
                namespace=self._namespace, logger=self._logger)
            if not self._current_cr:
                # CR was present during __init__ but gone now — treat as absent.
                self._logger.warning(
                    "FNCMCluster CR disappeared between init and prepare — treating as absent")
                self._cr_present = False
            else:
                cr_details = self._kube.cr_details
                self._cr_details = cr_details

        # ── Backup and recreate CCxUpgrade folder ────────────────────────────
        if os.path.exists(self._download_location):
            self._logger.info("Backing up existing CCxUpgrade folder")
            if not os.path.exists(os.path.join(os.getcwd(), "backups")):
                os.mkdir(os.path.join(os.getcwd(), "backups"))
            now = datetime.now()
            dt_string = now.strftime("%Y-%m-%d_%H-%M")
            zip_folder(os.path.join(os.getcwd(), "backups", f"CCxUpgrade_{self._namespace}_{dt_string}"),
                       self._download_location)
            shutil.rmtree(self._download_location)
        else:
            self._logger.info(f"Creating CCxUpgrade/{self._namespace} folder")

        os.makedirs(self._download_location)
        os.makedirs(self._cr_template_save_location, exist_ok=True)

        # ── Content CR: save deployed copy, generate updated copy ────────────
        if self._cr_present:
            current_version = self._cr_details.get("version", "unknown").replace(".", "")

            self._current_cr_template_save_location = os.path.join(
                self._cr_template_save_location, "content_deployed_cr.yaml")
            self._updated_cr_template_save_location = os.path.join(
                self._cr_template_save_location, f"content_{upgrade_version}_cr.yaml")

            self._logger.info(f"Saving deployed content CR to {self._current_cr_template_save_location}")
            write_yaml_to_file(self._current_cr, self._current_cr_template_save_location)

            self._logger.info(f"Generating updated content CR at: {self._updated_cr_template_save_location}")
            updated_cr, update_list = self.update_cr_values()
            self._updates_list = update_list
            write_yaml_to_file(updated_cr, self._updated_cr_template_save_location)

            # Metrics are content-component specific (CPE, GraphQL, CMIS)
            self._generate_metrics_yamls(updated_cr)
        else:
            self._logger.info("No FNCMCluster CR — skipping content CR preparation and metrics generation")

        # ── AI Services CR: fetch, save deployed copy, generate updated copy ─
        self._prepare_ai_services_upgrade_cr(upgrade_version)

        # ── Enhanced Extraction (WDU) CR: fetch, save deployed copy, generate updated copy ─
        self._prepare_wdu_upgrade_cr(upgrade_version)

        # ── Model Gateway / Redis CRs: save deployed copy, plan version patch ─
        self._prepare_operand_cr_upgrades(upgrade_version)

    @staticmethod
    def _is_newer_version(target: str, current: str) -> bool:
        """Return True if *target* is a newer version than *current* (PEP 440)."""
        try:
            return Version(target) > Version(current)
        except InvalidVersion:
            return target != current

    @staticmethod
    def _clean_operand_cr(cr: dict) -> dict:
        """Return a copy of *cr* without server-populated fields, for saving to disk."""
        cleaned = copy.deepcopy(cr)
        cleaned.pop("status", None)
        for field in ("creationTimestamp", "generation", "resourceVersion", "uid", "managedFields"):
            cleaned.get("metadata", {}).pop(field, None)
        cleaned.get("metadata", {}).get("annotations", {}).pop(
            "kubectl.kubernetes.io/last-applied-configuration", None)
        return cleaned

    def _prepare_operand_cr_upgrades(self, upgrade_version: str):
        """
        Plan the version bump for each deployed Model Gateway / Redis CR.

        Only spec.version (and the Model Gateway ``release`` label) change; the
        rest of the customer's CR is left untouched. The deployed CR and the CR
        as it will look after the bump are saved under CCxUpgrade/<ns>/CustomResources/.
        The plan is applied later by apply_upgraded_cr().

        Args:
            upgrade_version: Target version string with dots removed (e.g. "2612").
        """
        self._operand_patches = []
        self._operand_updates_list = []

        for op in self._operand_crs:
            label, name, current_cr = op["label"], op["name"], op["cr"]
            target = self._target_operand_versions.get(op["key"])
            current = str(current_cr.get("spec", {}).get("version", ""))

            if not target:
                self._logger.warning(f"No target version for {label} in version.toml — skipping '{name}'")
                continue
            if not current:
                self._logger.warning(f"{label} CR '{name}' has no spec.version — skipping")
                continue
            if not self._is_newer_version(target, current):
                self._logger.info(f"{label} CR '{name}' is at {current} (target {target}) — no update needed")
                continue

            body = {"spec": {"version": target}}
            updated_cr = self._clean_operand_cr(current_cr)
            updated_cr["spec"]["version"] = target
            changes = [f"spec.version {current} → {target}"]
            if op["release_label"] and "release" in current_cr.get("metadata", {}).get("labels", {}):
                body["metadata"] = {"labels": {"release": target}}
                updated_cr["metadata"]["labels"]["release"] = target
                changes.append("release label")

            file_stem = f"{op['key'].replace('-', '_')}_{name}"
            write_yaml_to_file(self._clean_operand_cr(current_cr), os.path.join(
                self._cr_template_save_location, f"{file_stem}_deployed_cr.yaml"))
            write_yaml_to_file(updated_cr, os.path.join(
                self._cr_template_save_location, f"{file_stem}_{upgrade_version}_cr.yaml"))

            self._operand_patches.append({**op, "body": body, "current": current, "target": target})
            self._operand_updates_list.append(f"{label} '{name}': {', '.join(changes)}")
            self._logger.info(f"Planned {label} CR '{name}' update: {changes}")

    @staticmethod
    def _deep_merge(base: dict, overlay: dict) -> dict:
        """Recursively merge *overlay* into *base*, returning a new dict.

        For each key in *overlay*:
        - If both values are dicts, recurse.
        - Otherwise the *overlay* value wins (user-configured values are
          preserved; new template keys present only in *base* are kept).

        Args:
            base:    Template dict (provides new keys/structure).
            overlay: Deployed CR dict (provides user-configured values).

        Returns:
            Merged dict — a new object; neither input is mutated.
        """
        result = copy.deepcopy(base)
        for key, value in overlay.items():
            if key in result and isinstance(result[key], dict) and isinstance(value, dict):
                result[key] = Upgrade._deep_merge(result[key], value)
            else:
                result[key] = copy.deepcopy(value)
        return result

    def _prepare_ai_services_upgrade_cr(self, upgrade_version: str):
        """
        Fetch the deployed CCXAIServices CR, save it as a backup, apply
        surgical version/license updates, and save the upgraded copy.

        Only the fields that must change on upgrade are mutated; all other
        customer-configured values are preserved as-is.  This mirrors the
        content CR pattern in update_cr_values() and avoids bloating the
        CR with full-template defaults.

        If no CCXAIServices CR exists in the namespace (content-only
        deployment) the method logs an info message and returns without error.

        Args:
            upgrade_version: Target version string with dots removed (e.g. "2610").
        """
        try:
            ai_cr = self._kube.get_ai_services_cr(self._namespace, self._logger)
            if not ai_cr:
                self._logger.info(
                    "No CCXAIServices CR found in namespace — skipping AI Services CR upgrade")
                return

            # ── Read target version values from the full CR template ──────────
            # We only read release and appVersion from the template; we do NOT
            # merge the whole template structure into the deployed CR.
            target_app_version = None
            target_release = None
            ai_template_path = self.required_file_paths.get("ibm_ai_services_full_cr.yaml", "")
            if ai_template_path and os.path.exists(ai_template_path):
                try:
                    with open(ai_template_path, "r") as _f:
                        ai_full_template = yaml.safe_load(_f)
                    target_release = ai_full_template["metadata"]["labels"].get("release")
                    target_app_version = ai_full_template["spec"].get("appVersion")
                    self._logger.info(
                        f"Loaded AI Services full CR template: release={target_release}, "
                        f"appVersion={target_app_version}")
                except Exception as e:
                    self._logger.warning(
                        f"Could not read AI Services full CR template: {e}")
            else:
                self._logger.warning(
                    "ibm_ai_services_full_cr.yaml not found in required_file_paths — "
                    "version fields will not be updated")

            ai_update_list: list = []

            # ── Start from the deployed CR — surgical updates only ────────────
            updated_ai_cr = copy.deepcopy(ai_cr)

            # ── Apply target version fields ───────────────────────────────────
            if target_release and is_key_present(updated_ai_cr, "release"):
                updated_ai_cr["metadata"]["labels"]["release"] = target_release
                ai_update_list.append(f"Updated release label to {target_release}")

            if target_app_version and is_key_present(updated_ai_cr, "appVersion"):
                updated_ai_cr["spec"]["appVersion"] = target_app_version
                ai_update_list.append(f"Updated appVersion to {target_app_version}")

            # ── Map license token to sc_ccx_license_model ────────────────────
            # CCx.Pre.* tokens       → "Premium"
            # CCx.CP4BA.*.Premium    → "CCx.CP4BA.Premium"  (DBACLD-261229, enabled Oct 9)
            # everything else        → "Essentials"
            if self._selected_license and is_key_present(updated_ai_cr, "sc_ccx_license_model"):
                _tokens      = {t.strip() for t in self._selected_license.split(",")}
                _prem        = {"CCx.Pre.AU", "CCx.Pre.EP", "CCx.Pre.PE"}
                _cp4ba_prem  = {"CCx.CP4BA.NonProd.Premium", "CCx.CP4BA.Prod.Premium", "CCx.CP4BA.User.Premium"}
                if _tokens & _cp4ba_prem:
                    _ai_license = "CCx.CP4BA.Premium"
                elif _tokens & _prem:
                    _ai_license = "Premium"
                else:
                    _ai_license = "Essentials"
                updated_ai_cr["spec"]["shared_configuration"]["sc_ccx_license_model"] = _ai_license
                ai_update_list.append(f"Updated sc_ccx_license_model to {_ai_license}")

            # ── Remove status field ───────────────────────────────────────────
            if is_key_present(updated_ai_cr, "status"):
                updated_ai_cr.pop("status")
                ai_update_list.append("Removed status field")

            # ── Ensure CustomResources folder exists ──────────────────────────
            os.makedirs(self._cr_template_save_location, exist_ok=True)

            # ── Save deployed (current) copy ──────────────────────────────────
            deployed_path = os.path.join(
                self._cr_template_save_location, "ai_services_deployed_cr.yaml")
            write_yaml_to_file(ai_cr, deployed_path)
            self._logger.info(f"Saved deployed AI Services CR to {deployed_path}")

            # ── Save upgraded copy and record path for apply phase ────────────
            upgraded_path = os.path.join(
                self._cr_template_save_location,
                f"ai_services_{upgrade_version}_cr.yaml")
            write_yaml_to_file(updated_ai_cr, upgraded_path)
            self._logger.info(f"Saved upgraded AI Services CR to {upgraded_path}")
            self._updated_ai_cr_template_save_location = upgraded_path

            self._ai_updates_list = ai_update_list
            self._logger.info(f"AI Services CR upgrade prepared. Updates: {ai_update_list}")

        except Exception as e:
            self._logger.exception(
                "Exception while preparing AI Services upgrade CR", e)

    def _prepare_wdu_upgrade_cr(self, upgrade_version: str):
        """
        Fetch the deployed CCXWDUServices CR, save it as a backup, apply
        surgical version updates, and save the upgraded copy.

        Mirrors _prepare_ai_services_upgrade_cr(): only the release label and
        spec.appVersion are taken from the full CR template and the status
        field is removed; every other customer-configured value is preserved.
        If no CCXWDUServices CR exists the method returns without error.

        Args:
            upgrade_version: Target version string with dots removed (e.g. "2620").
        """
        try:
            wdu_cr = self._kube.get_wdu_cr(self._namespace, self._logger)
            if not wdu_cr:
                self._logger.info(
                    "No CCXWDUServices CR found in namespace — skipping WDU CR upgrade")
                return

            # ── Read target version values from the full CR template ──────────
            target_app_version = None
            target_release = None
            wdu_template_path = self.required_file_paths.get("ibm_wdu_services_full_cr.yaml", "")
            if wdu_template_path and os.path.exists(wdu_template_path):
                try:
                    with open(wdu_template_path, "r") as _f:
                        wdu_full_template = yaml.safe_load(_f)
                    target_release = wdu_full_template["metadata"]["labels"].get("release")
                    target_app_version = wdu_full_template["spec"].get("appVersion")
                    self._logger.info(
                        f"Loaded WDU full CR template: release={target_release}, "
                        f"appVersion={target_app_version}")
                except Exception as e:
                    self._logger.warning(f"Could not read WDU full CR template: {e}")
            else:
                self._logger.warning(
                    "ibm_wdu_services_full_cr.yaml not found in required_file_paths — "
                    "version fields will not be updated")

            wdu_update_list: list = []

            # ── Start from the deployed CR — surgical updates only ────────────
            updated_wdu_cr = copy.deepcopy(wdu_cr)

            if target_release and is_key_present(updated_wdu_cr, "release"):
                updated_wdu_cr["metadata"]["labels"]["release"] = target_release
                wdu_update_list.append(f"Updated release label to {target_release}")

            if target_app_version and is_key_present(updated_wdu_cr, "appVersion"):
                updated_wdu_cr["spec"]["appVersion"] = target_app_version
                wdu_update_list.append(f"Updated appVersion to {target_app_version}")

            if is_key_present(updated_wdu_cr, "status"):
                updated_wdu_cr.pop("status")
                wdu_update_list.append("Removed status field")

            os.makedirs(self._cr_template_save_location, exist_ok=True)

            # ── Save deployed (current) copy ──────────────────────────────────
            deployed_path = os.path.join(
                self._cr_template_save_location, "wdu_deployed_cr.yaml")
            write_yaml_to_file(wdu_cr, deployed_path)
            self._logger.info(f"Saved deployed WDU CR to {deployed_path}")

            # ── Save upgraded copy and record path for apply phase ────────────
            upgraded_path = os.path.join(
                self._cr_template_save_location, f"wdu_{upgrade_version}_cr.yaml")
            write_yaml_to_file(updated_wdu_cr, upgraded_path)
            self._logger.info(f"Saved upgraded WDU CR to {upgraded_path}")
            self._updated_wdu_cr_template_save_location = upgraded_path

            self._wdu_updates_list = wdu_update_list
            self._logger.info(f"WDU CR upgrade prepared. Updates: {wdu_update_list}")

        except Exception as e:
            self._logger.exception(
                "Exception while preparing WDU upgrade CR", e)

    def _generate_metrics_yamls(self, cr_data):
        """
        Generate usage metering metrics YAML files for deployed Content Cortex components.
        
        This method analyzes the Custom Resource to determine which components are deployed
        (CPE, GraphQL, CMIS) and generates the corresponding IBMServiceMeterDefinition YAMLs
        in the CCxUpgrade/Metrics folder.
        
        Args:
            cr_data: The Custom Resource dictionary containing deployment configuration
        """
        try:
            self._logger.info("Generating usage metering metrics for deployed components")
            
            # Create Metrics folder if it doesn't exist
            if not os.path.exists(self._metrics_save_location):
                os.makedirs(self._metrics_save_location)
                self._logger.info(f"Created metrics folder: {self._metrics_save_location}")
            
            # Extract component deployment status from CR
            deployment_properties = {}
            
            # Add the selected license to deployment properties for metrics generation
            if self._selected_license:
                deployment_properties['LICENSE'] = self._selected_license
                self._logger.info(f"Using license model for metrics: {self._selected_license}")
            else:
                self._logger.warning("No license model selected, metrics generation may fail")
            
            # Check if content_optional_components exists in the CR
            if 'spec' in cr_data and 'content_optional_components' in cr_data['spec']:
                optional_components = cr_data['spec']['content_optional_components']
                
                # Map CR component names to metrics generator component names
                # CPE is enabled if 'cpe' is true
                deployment_properties['CPE'] = optional_components.get('cpe', False)
                
                # GraphQL is enabled if 'graphql' is true
                deployment_properties['GRAPHQL'] = optional_components.get('graphql', False)
                
                # CMIS is enabled if 'cmis' is true
                deployment_properties['CMIS'] = optional_components.get('cmis', False)
                
                self._logger.info(f"Component deployment status: CPE={deployment_properties['CPE']}, "
                                f"GraphQL={deployment_properties['GRAPHQL']}, CMIS={deployment_properties['CMIS']}")
            else:
                self._logger.warning("No content_optional_components found in CR, skipping metrics generation")
                return
            
            # Initialize the metrics generator with the CCxUpgrade/Metrics folder
            metrics_generator = GenerateMetrics(
                deployment_properties=deployment_properties,
                namespace=self._namespace,
                logger=self._logger
            )
            
            # Override the generated folder to use CCxUpgrade/Metrics instead of generatedFiles
            metrics_generator._generated_folder = Path(self._metrics_save_location)
            
            # Generate metrics for all deployed components
            success = metrics_generator.generate_all_metrics()
            
            if success:
                self._logger.info(f"✓ Successfully generated metrics YAMLs in CCxUpgrade/{self._namespace}/Metrics folder")
                print()
                print(Panel.fit(
                    "[bold green]✓ Metrics YAMLs Generated[/bold green]\n\n"
                    f"Usage metering metrics have been generated in:\n"
                    f"[cyan]{self._metrics_save_location}[/cyan]\n\n"
                    "These metrics will be applied during the upgrade process.",
                    border_style="green"
                ))
            else:
                self._logger.warning("⚠ Some metrics failed to generate, check logs for details")
                print()
                print(Panel.fit(
                    "[bold yellow]⚠ Metrics Generation Warning[/bold yellow]\n\n"
                    "Some metrics YAMLs may not have been generated.\n"
                    "Check the logs for details.",
                    border_style="yellow"
                ))
                
        except Exception as e:
            self._logger.error(f"Error generating metrics YAMLs: {str(e)}")
            print()
            print(Panel.fit(
                f"[bold red]✗ Metrics Generation Error[/bold red]\n\n"
                f"Failed to generate metrics YAMLs: {str(e)}\n\n"
                "The upgrade can continue, but metrics may need to be generated manually.",
                border_style="red"
            ))

    # logic to scale down and wait for pods replica count to be zero
    # additional logic is there to scale up the pods if required which can be done using scale="up"
    def scale_pods(self, scale="down", progress=None):
        """
        Scale down deployments before upgrade.
        
        Note: This method is called from apply_upgraded_cr() which handles the UI display.
        No UI output is needed here as it's part of the larger upgrade flow.
        """
        try:
            upgrade_version = self._version_details["version"]
            
            self._logger.info(f"Scaling down IBM Content Cortex Deployments")

            cr_name = self._cr_details["name"]
            deployments = self._kube.get_deployments_by_owner_reference(
                namespace=self._namespace,
                owner_reference_name=cr_name)

            self._logger.info(f"Scaling down current IBM Content Cortex Operator pod before upgrading")

            # Scale down older operator pod before upgrading (if deployment info is available)
            if "deployment" in self._operator_details and self._operator_details["deployment"]:
                operator_deployment = self._operator_details["deployment"]
                self._kube.scale_operator_deployment(namespace=self._namespace,
                                                     deployment_name=operator_deployment,
                                                     scale="down")
                self._logger.info(f"Successfully scaled down operator deployment: {operator_deployment}")
            else:
                self._logger.warning("Operator deployment information not available, skipping scale down")

        except KeyError as e:
            self._logger.error(f"Missing required key in operator details: {e}")
            raise
        except Exception as e:
            self._logger.error(f"Error in scaling down pods function: {e}")
            raise

    # Ask if the CR should be updated, if user does not want to update CR we will just update the Operators
    # IF CR is to be updated then we will scale pods down , apply the latest CR and then upgrade the operator
    def apply_upgraded_cr(self, progress=None):
        """
        Apply upgraded Custom Resources (FNCMCluster, CCXAIServices and/or CCXWDUServices) with
        live table progress tracking, then apply metering metrics.

        The FNCMCluster CR apply is fatal on failure (exits).
        The CCXAIServices and CCXWDUServices CR applies are non-fatal — a failure is reported and the
        user is directed to the saved file for manual application.

        Args:
            progress: Not used; retained for call-site compatibility.
        """
        from rich.live import Live
        from rich.table import Table
        from rich.text import Text
        from threading import Lock

        _has_content_cr  = bool(self._updated_cr_template_save_location)
        _has_ai_services = bool(self._updated_ai_cr_template_save_location and
                                os.path.exists(self._updated_ai_cr_template_save_location))
        _has_wdu         = bool(self._updated_wdu_cr_template_save_location and
                                os.path.exists(self._updated_wdu_cr_template_save_location))
        _has_operands    = bool(self._operand_patches)

        # Collect metrics files now so the row can be pre-populated as Skipped/Pending
        _metrics_files = []  # list of (rel_display_name, abs_path)
        if os.path.exists(self._metrics_save_location):
            for _dirpath, _dirs, _fnames in os.walk(self._metrics_save_location):
                for _fname in sorted(_fnames):
                    if _fname.endswith(".yaml") or _fname.endswith(".yml"):
                        _abs = os.path.join(_dirpath, _fname)
                        _rel = os.path.relpath(_abs, self._metrics_save_location)
                        _metrics_files.append((_rel, _abs))
        _has_metrics = bool(_metrics_files)

        self._logger.info("Applying upgraded Custom Resource(s)")

        # Build the ordered status dict dynamically so skipped rows are visible
        application_status = {
            "Applying FNCMCluster CR":   {
                "status": "⏳ Pending" if _has_content_cr  else "⏳ Skipped",
                "details": "" if _has_content_cr else "No FNCMCluster CR in this deployment",
            },
            "Applying CCXAIServices CR": {
                "status": "⏳ Pending" if _has_ai_services else "⏳ Skipped",
                "details": "" if _has_ai_services else "No AI Services CR in this deployment",
            },
            "Applying CCXWDUServices CR": {
                "status": "⏳ Pending" if _has_wdu else "⏳ Skipped",
                "details": "" if _has_wdu else "No Enhanced Extraction (WDU) CR in this deployment",
            },
            "Applying MG / Redis CRs": {
                "status": "⏳ Pending" if _has_operands else "⏳ Skipped",
                "details": "" if _has_operands else "No MG / Redis CR needs a version update",
            },
            "Applying Metrics": {
                "status": "⏳ Pending" if _has_metrics else "⏳ Skipped",
                "details": "" if _has_metrics else "No metrics generated for this deployment",
            },
            "Restarting UMS Operator": {
                "status": "⏳ Pending" if _has_metrics else "⏳ Skipped",
                "details": "" if _has_metrics else "No metrics applied, restart not needed",
            },
        }
        status_lock = Lock()

        def create_status_table():
            table = Table(
                title="📦 Applying Upgraded Custom Resource(s)",
                show_header=True,
                header_style="bold cyan",
                border_style="cyan",
                title_style="bold cyan",
            )
            table.add_column("Application Phase", style="cyan", width=35)
            table.add_column("Status",            style="white", width=20)
            table.add_column("Details",           style="white", width=40)

            for phase, info in application_status.items():
                status  = info["status"]
                details = info["details"]
                if "✓" in status or "Complete" in status:
                    style = "green"
                elif "🔄" in status or "Applying" in status or "Scaling" in status or "Patching" in status:
                    style = "yellow"
                elif "✗" in status or "Error" in status:
                    style = "red"
                elif "Skipped" in status:
                    style = "dim white"
                else:
                    style = "dim white"

                table.add_row(
                    phase,
                    Text(status, style=style),
                    Text(details, style="dim white" if not details else "white"),
                )
            return table

        ai_cr_failed = False  # non-fatal; tracked to show warning after live block
        wdu_cr_failed = False  # non-fatal; tracked to show warning after live block

        failed_operand_patches = []  # non-fatal; shown with manual kubectl commands
        ums_restart_failed = False   # non-fatal; shows manual kubectl command after live block

        with Live(create_status_table(), console=self._console, refresh_per_second=4) as live:
            # ── Phase 1: Apply FNCMCluster CR (fatal on failure) ─────────────
            if _has_content_cr:
                with status_lock:
                    application_status["Applying FNCMCluster CR"]["status"] = "🔄 Applying..."
                    application_status["Applying FNCMCluster CR"]["details"] = \
                        "Applying upgraded FNCMCluster CR to cluster"
                    live.update(create_status_table())

                self._logger.info(f"Applying FNCMCluster CR: {self._updated_cr_template_save_location}")
                try:
                    cr_applied = self._kube.apply_cluster_resource_files(
                        resource_file=self._updated_cr_template_save_location,
                        resource_type="Custom Resource",
                        namespace=self._namespace,
                    )
                    if not cr_applied:
                        raise Exception("apply_cluster_resource_files returned False")
                except Exception as e:
                    with status_lock:
                        application_status["Applying FNCMCluster CR"]["status"] = "✗ Error"
                        application_status["Applying FNCMCluster CR"]["details"] = \
                            f"Error: {str(e)[:35]}"
                        live.update(create_status_table())

                    self._logger.error(f"Failed to apply FNCMCluster CR: {e}")
                    print()
                    print(Text("Failed to apply upgraded FNCMCluster Custom Resource.", style="bold red"))
                    exit(1)

                with status_lock:
                    application_status["Applying FNCMCluster CR"]["status"] = "✓ Complete"
                    application_status["Applying FNCMCluster CR"]["details"] = \
                        "FNCMCluster CR applied successfully"
                    live.update(create_status_table())

                self._logger.info("Upgraded FNCMCluster CR applied successfully")

            # ── Phase 2: Apply CCXAIServices CR (non-fatal on failure) ────────
            if _has_ai_services:
                with status_lock:
                    application_status["Applying CCXAIServices CR"]["status"] = "🔄 Applying..."
                    application_status["Applying CCXAIServices CR"]["details"] = \
                        "Applying upgraded CCXAIServices CR to cluster"
                    live.update(create_status_table())

                self._logger.info(
                    f"Applying CCXAIServices CR: {self._updated_ai_cr_template_save_location}")
                try:
                    ai_applied = self._kube.apply_cluster_resource_files(
                        resource_file=self._updated_ai_cr_template_save_location,
                        resource_type="Custom Resource",
                        namespace=self._namespace,
                    )
                    if not ai_applied:
                        raise Exception("apply_cluster_resource_files returned False")

                    with status_lock:
                        application_status["Applying CCXAIServices CR"]["status"] = "✓ Complete"
                        application_status["Applying CCXAIServices CR"]["details"] = \
                            "CCXAIServices CR applied successfully"
                        live.update(create_status_table())

                    self._logger.info("Upgraded CCXAIServices CR applied successfully")

                except Exception as e:
                    ai_cr_failed = True
                    with status_lock:
                        application_status["Applying CCXAIServices CR"]["status"] = "✗ Error"
                        application_status["Applying CCXAIServices CR"]["details"] = \
                            f"Error: {str(e)[:35]}"
                        live.update(create_status_table())

                    self._logger.error(f"Failed to apply CCXAIServices CR: {e}")

            # ── Phase 2a: Apply CCXWDUServices CR (non-fatal on failure) ──────
            if _has_wdu:
                with status_lock:
                    application_status["Applying CCXWDUServices CR"]["status"] = "🔄 Applying..."
                    application_status["Applying CCXWDUServices CR"]["details"] = \
                        "Applying upgraded CCXWDUServices CR to cluster"
                    live.update(create_status_table())

                self._logger.info(
                    f"Applying CCXWDUServices CR: {self._updated_wdu_cr_template_save_location}")
                try:
                    wdu_applied = self._kube.apply_cluster_resource_files(
                        resource_file=self._updated_wdu_cr_template_save_location,
                        resource_type="Custom Resource",
                        namespace=self._namespace,
                    )
                    if not wdu_applied:
                        raise Exception("apply_cluster_resource_files returned False")

                    with status_lock:
                        application_status["Applying CCXWDUServices CR"]["status"] = "✓ Complete"
                        application_status["Applying CCXWDUServices CR"]["details"] = \
                            "CCXWDUServices CR applied successfully"
                        live.update(create_status_table())

                    self._logger.info("Upgraded CCXWDUServices CR applied successfully")

                except Exception as e:
                    wdu_cr_failed = True
                    with status_lock:
                        application_status["Applying CCXWDUServices CR"]["status"] = "✗ Error"
                        application_status["Applying CCXWDUServices CR"]["details"] = \
                            f"Error: {str(e)[:35]}"
                        live.update(create_status_table())

                    self._logger.error(f"Failed to apply CCXWDUServices CR: {e}")

            # ── Phase 2b: Patch Model Gateway / Redis CR versions (non-fatal) ─
            if _has_operands:
                _row = "Applying MG / Redis CRs"
                with status_lock:
                    application_status[_row]["status"] = "🔄 Applying..."
                    application_status[_row]["details"] = \
                        f"Updating {len(self._operand_patches)} CR version(s)"
                    live.update(create_status_table())

                for _p in self._operand_patches:
                    try:
                        self._custom_api.patch_namespaced_custom_object(
                            group=_p["group"], version=_p["version"], namespace=self._namespace,
                            plural=_p["plural"], name=_p["name"], body=_p["body"],
                        )
                        self._logger.info(
                            f"Patched {_p['label']} CR '{_p['name']}': {_p['current']} -> {_p['target']}")
                    except Exception as _e:
                        failed_operand_patches.append(_p)
                        self._logger.error(f"Failed to patch {_p['label']} CR '{_p['name']}': {_e}")

                with status_lock:
                    _done = len(self._operand_patches) - len(failed_operand_patches)
                    if not failed_operand_patches:
                        application_status[_row]["status"] = "✓ Complete"
                        application_status[_row]["details"] = f"{_done} CR version(s) updated"
                    else:
                        application_status[_row]["status"] = "✗ Error"
                        application_status[_row]["details"] = \
                            f"{_done} updated, {len(failed_operand_patches)} failed"
                    live.update(create_status_table())

            # ── Phase 3: Apply metrics ────────────────────────────────────────
            if _has_metrics:
                with status_lock:
                    application_status["Applying Metrics"]["status"] = "🔄 Applying..."
                    application_status["Applying Metrics"]["details"] = \
                        f"Applying {len(_metrics_files)} metrics file(s)"
                    live.update(create_status_table())

                metrics_applied = 0
                metrics_failed  = 0
                for _rel, _abs in _metrics_files:
                    try:
                        ok = self._kube.apply_cluster_resource_files(
                            resource_file=_abs,
                            resource_type="IBMServiceMeterDefinition",
                            namespace=self._namespace,
                        )
                        if ok:
                            metrics_applied += 1
                            self._logger.info(f"Applied metrics file: {_rel}")
                        else:
                            metrics_failed += 1
                            self._logger.warning(f"Metrics file returned False: {_rel}")
                    except Exception as _e:
                        metrics_failed += 1
                        self._logger.error(f"Error applying metrics file {_rel}: {_e}")

                with status_lock:
                    if metrics_failed == 0:
                        application_status["Applying Metrics"]["status"] = "✓ Complete"
                        application_status["Applying Metrics"]["details"] = \
                            f"{metrics_applied} metric(s) applied"
                    else:
                        application_status["Applying Metrics"]["status"] = "⚠ Partial"
                        application_status["Applying Metrics"]["details"] = \
                            f"{metrics_applied} applied, {metrics_failed} failed"
                    live.update(create_status_table())

                # ── Phase 4: Restart UMS operator (non-fatal) ─────────────────
                # DBACLD-281006: UMS must be respun after the metrics are applied,
                # otherwise the UMS cronjobs fail with "productId is required".
                _ums_row = "Restarting UMS Operator"
                if metrics_applied == 0:
                    with status_lock:
                        application_status[_ums_row]["status"] = "⏳ Skipped"
                        application_status[_ums_row]["details"] = "No metrics applied, restart not needed"
                        live.update(create_status_table())
                else:
                    with status_lock:
                        application_status[_ums_row]["status"] = "🔄 Restarting..."
                        application_status[_ums_row]["details"] = "Restarting UMS operator"
                        live.update(create_status_table())

                    try:
                        _restarted = self._kube.restart_deployments_by_label(
                            namespace=self._namespace,
                            label_selector="app.kubernetes.io/name=ibm-usage-metering-operator",
                        )
                        with status_lock:
                            if _restarted:
                                application_status[_ums_row]["status"] = "✓ Complete"
                                application_status[_ums_row]["details"] = \
                                    f"Restarted {', '.join(_restarted)}"
                            else:
                                application_status[_ums_row]["status"] = "⏳ Skipped"
                                application_status[_ums_row]["details"] = "UMS operator deployment not found"
                            live.update(create_status_table())
                        if _restarted:
                            self._logger.info(f"Restarted UMS operator deployment(s): {_restarted}")
                        else:
                            self._logger.warning("No UMS operator deployment found to restart")
                    except Exception as _e:
                        ums_restart_failed = True
                        with status_lock:
                            application_status[_ums_row]["status"] = "✗ Error"
                            application_status[_ums_row]["details"] = f"Error: {str(_e)[:35]}"
                            live.update(create_status_table())
                        self._logger.error(f"Failed to restart UMS operator: {_e}")

        print()
        _failed_crs = [_n for _n, _failed in (("AI Services", ai_cr_failed),
                                              ("Enhanced Extraction (WDU)", wdu_cr_failed)) if _failed]
        _applied_crs = [_n for _n, _has in (("CCXAIServices", _has_ai_services),
                                            ("CCXWDUServices", _has_wdu)) if _has]
        if _has_content_cr and not _failed_crs:
            print(Text("Upgraded Custom Resource(s) applied successfully", style="bold green"))
        elif _has_content_cr and _failed_crs:
            print(Text(f"FNCMCluster CR applied. {' and '.join(_failed_crs)} CR apply failed — "
                       f"see warning below.", style="bold yellow"))
        elif not _has_content_cr and _applied_crs and not _failed_crs:
            print(Text(f"Upgraded {' and '.join(_applied_crs)} "
                       f"CR{'s' if len(_applied_crs) > 1 else ''} applied successfully",
                       style="bold green"))

        if failed_operand_patches:
            _cmds = "\n".join(
                f"  [cyan]kubectl patch {_p['plural']}.{_p['group']} {_p['name']} -n {self._namespace} "
                f"--type merge -p '{json.dumps(_p['body'])}'[/cyan]"
                for _p in failed_operand_patches)
            print()
            print(Panel(
                f"[bold yellow]⚠ Some Model Gateway / Redis CR versions were not updated.[/bold yellow]\n\n"
                f"These instances keep running the previous release. Apply the update manually:\n\n{_cmds}",
                title="[bold yellow]Manual Patch Required — MG / Redis[/bold yellow]",
                border_style="yellow",
                padding=(1, 2),
            ))

        if ai_cr_failed:
            print()
            print(Panel(
                f"[bold yellow]⚠ CCXAIServices CR was not applied to the cluster.[/bold yellow]\n\n"
                f"The upgraded CR has been saved and can be applied manually:\n\n"
                f"  [cyan]kubectl apply -f {self._updated_ai_cr_template_save_location}"
                f" -n {self._namespace}[/cyan]",
                title="[bold yellow]Manual Apply Required — AI Services CR[/bold yellow]",
                border_style="yellow",
                padding=(1, 2),
            ))

        if ums_restart_failed:
            print()
            print(Panel(
                f"[bold yellow]⚠ The UMS operator was not restarted.[/bold yellow]\n\n"
                f"Usage metering cronjobs may fail with 'productId is required' until it is restarted:\n\n"
                f"  [cyan]kubectl rollout restart deployment -l "
                f"app.kubernetes.io/name=ibm-usage-metering-operator -n {self._namespace}[/cyan]",
                title="[bold yellow]Manual Restart Required — UMS Operator[/bold yellow]",
                border_style="yellow",
                padding=(1, 2),
            ))

        if wdu_cr_failed:
            print()
            print(Panel(
                f"[bold yellow]⚠ CCXWDUServices CR was not applied to the cluster.[/bold yellow]\n\n"
                f"The upgraded CR has been saved and can be applied manually:\n\n"
                f"  [cyan]kubectl apply -f {self._updated_wdu_cr_template_save_location}"
                f" -n {self._namespace}[/cyan]",
                title="[bold yellow]Manual Apply Required — Enhanced Extraction (WDU) CR[/bold yellow]",
                border_style="yellow",
                padding=(1, 2),
            ))

    def _apply_metrics_yamls(self):
        """
        Apply usage metering metrics YAML files with table-based progress tracking.
        
        This method checks for metrics files in the CCxUpgrade/<namespace>/Metrics folder and applies
        them to the cluster with a live-updating table similar to the mustgather UI.
        """
        from rich.live import Live
        from rich.table import Table
        from rich.text import Text
        from threading import Lock
        
        try:
            # Check if metrics folder exists and has files.
            # Metrics are organised into per-component subfolders (cpe/, graphql/, cmis/);
            # walk the whole tree so both flat and subfolder layouts are handled.
            if not os.path.exists(self._metrics_save_location):
                self._logger.info("No metrics folder found, skipping metrics deployment")
                return

            metrics_files = []  # list of (relative_display_name, absolute_path)
            for dirpath, _dirnames, filenames in os.walk(self._metrics_save_location):
                for filename in sorted(filenames):
                    if filename.endswith('.yaml') or filename.endswith('.yml'):
                        abs_path = os.path.join(dirpath, filename)
                        rel = os.path.relpath(abs_path, self._metrics_save_location)
                        metrics_files.append((rel, abs_path))

            if not metrics_files:
                self._logger.info("No metrics files found, skipping metrics deployment")
                return

            self._logger.info(f"Applying {len(metrics_files)} metrics YAML(s)")

            # Initialize status tracking for each metrics file
            metrics_status = {}
            for rel_name, _abs_path in metrics_files:
                metrics_status[rel_name] = {"status": "⏳ Pending", "details": ""}
            
            status_lock = Lock()
            
            def create_metrics_table():
                """Create a fresh status table with current metrics application status"""
                table = Table(
                    title="📊 Applying Usage Metering Metrics",
                    show_header=True,
                    header_style="bold cyan",
                    border_style="cyan",
                    title_style="bold cyan"
                )
                table.add_column("Metrics Component", style="cyan", width=25)
                table.add_column("Status", style="white", width=20)
                table.add_column("Details", style="white", width=50)
                
                for rel_name, info in metrics_status.items():
                    component = rel_name
                    status = info["status"]
                    details = info["details"]
                    
                    if "Complete" in status or "✓" in status:
                        style = "green"
                    elif "Applying" in status or "🔄" in status:
                        style = "yellow"
                    elif "Error" in status or "✗" in status:
                        style = "red"
                    else:
                        style = "dim white"
                    
                    table.add_row(
                        component,
                        Text(status, style=style),
                        Text(details, style="dim white" if not details else "white")
                    )
                return table
            
            # Start live display
            print()
            with Live(create_metrics_table(), console=self._console, refresh_per_second=4) as live:
                applied_count = 0
                failed_count = 0

                for rel_name, metrics_path in metrics_files:
                    with status_lock:
                        metrics_status[rel_name]["status"] = "🔄 Applying..."
                        metrics_status[rel_name]["details"] = f"Applying {rel_name}"
                        live.update(create_metrics_table())

                    self._logger.info(f"Applying metrics file: {rel_name}")

                    try:
                        success = self._kube.apply_cluster_resource_files(
                            resource_file=metrics_path,
                            resource_type="IBMServiceMeterDefinition",
                            namespace=self._namespace
                        )

                        if success:
                            applied_count += 1
                            with status_lock:
                                metrics_status[rel_name]["status"] = "✓ Complete"
                                metrics_status[rel_name]["details"] = "Metrics applied successfully"
                                live.update(create_metrics_table())
                            self._logger.info(f"✓ Successfully applied {rel_name}")
                        else:
                            failed_count += 1
                            with status_lock:
                                metrics_status[rel_name]["status"] = "✗ Failed"
                                metrics_status[rel_name]["details"] = "Application returned false"
                                live.update(create_metrics_table())
                            self._logger.warning(f"✗ Failed to apply {rel_name}")

                    except Exception as e:
                        failed_count += 1
                        error_msg = str(e)[:45] + "..." if len(str(e)) > 45 else str(e)
                        with status_lock:
                            metrics_status[rel_name]["status"] = "✗ Error"
                            metrics_status[rel_name]["details"] = error_msg
                            live.update(create_metrics_table())
                        self._logger.error(f"Error applying {rel_name}: {str(e)}")

            # Summary message
            print()
            if failed_count == 0:
                print(Text(f"✓ All {len(metrics_files)} metrics applied successfully", style="bold green"))
                self._logger.info(f"✓ All {len(metrics_files)} metrics applied successfully")
            else:
                print(Text(f"⚠ Applied {applied_count}/{len(metrics_files)} metrics ({failed_count} failed)",
                          style="bold yellow"))
                self._logger.warning(f"⚠ Applied {applied_count}/{len(metrics_files)} metrics ({failed_count} failed)")
                
        except Exception as e:
            error_msg = f"Error during metrics deployment: {str(e)}"
            print()
            print(Text(f"✗ {error_msg}", style="bold red"))
            self._logger.error(error_msg)

    # Function to display the post upgrade steps
    # Jason to fill this up as part of the upgrade steps
    def post_upgrade_steps(self):
        print("Here are the post upgrade steps to follow\n")
        print("TBA")
