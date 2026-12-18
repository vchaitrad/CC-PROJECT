from kubernetes import client, config
from kubernetes.client.rest import ApiException


class NodeCapacityChecker:
    def __init__(self):
        try:
            config.load_kube_config()
        except Exception:
            config.load_incluster_config()

        self.core = client.CoreV1Api()

    @staticmethod
    def cpu_millicores(value):
        value = str(value)
        if value.endswith("m"):
            return float(value[:-1])
        return float(value) * 1000

    @staticmethod
    def memory_mib(value):
        value = str(value)
        units = {
            "Ki": 1 / 1024,
            "Mi": 1,
            "Gi": 1024,
            "Ti": 1024 * 1024,
            "K": 1 / 1000,
            "M": 1,
            "G": 1000,
        }
        for suffix, factor in units.items():
            if value.endswith(suffix):
                return float(value[:-len(suffix)]) * factor
        return float(value) / (1024 * 1024)

    def node_snapshot(self):
        nodes = self.core.list_node().items
        pods = self.core.list_pod_for_all_namespaces().items
        snapshot = []

        for node in nodes:
            if not any(
                condition.type == "Ready" and condition.status == "True"
                for condition in (node.status.conditions or [])
            ):
                continue

            alloc = node.status.allocatable
            cpu_total = self.cpu_millicores(alloc["cpu"])
            mem_total = self.memory_mib(alloc["memory"])

            cpu_used = 0.0
            mem_used = 0.0

            for pod in pods:
                if pod.spec.node_name != node.metadata.name:
                    continue
                if pod.status.phase in ("Succeeded", "Failed"):
                    continue

                # Sum regular application-container requests per pod.
                app_cpu = 0.0
                app_mem = 0.0

                for container in pod.spec.containers or []:
                    requests = (
                        container.resources.requests or {}
                    ) if container.resources else {}
                    app_cpu += self.cpu_millicores(
                        requests.get("cpu", "0")
                    )
                    app_mem += self.memory_mib(
                        requests.get("memory", "0")
                    )

                # Traditional init containers run sequentially.
                # Use the maximum init request per resource, then compare
                # it with the sum of regular application-container requests.
                init_cpu = 0.0
                init_mem = 0.0

                for container in pod.spec.init_containers or []:
                    requests = (
                        container.resources.requests or {}
                    ) if container.resources else {}
                    init_cpu = max(
                        init_cpu,
                        self.cpu_millicores(requests.get("cpu", "0"))
                    )
                    init_mem = max(
                        init_mem,
                        self.memory_mib(requests.get("memory", "0"))
                    )

                cpu_used += max(app_cpu, init_cpu)
                mem_used += max(app_mem, init_mem)

            snapshot.append({
                "node": node.metadata.name,
                "cpu_total": cpu_total,
                "mem_total": mem_total,
                "cpu_free": max(0, cpu_total - cpu_used),
                "mem_free": max(0, mem_total - mem_used),
            })

        return snapshot

    def can_fit(self, cpu_m, memory_mib):
        """Choose the feasible node with the minimum residual imbalance score."""
        snapshot = self.node_snapshot()
        feasible = []

        for node in snapshot:
            if (node["cpu_free"] >= cpu_m
                    and node["mem_free"] >= memory_mib):
                cpu_total = node["cpu_total"]
                mem_total = node["mem_total"]

                if cpu_total <= 0 or mem_total <= 0:
                    continue

                cpu_residual = (node["cpu_free"] - cpu_m) / cpu_total
                mem_residual = (node["mem_free"] - memory_mib) / mem_total

                # Equation (6), as written in the research document.
                score = cpu_residual - mem_residual
                feasible.append((score, node["node"]))

        if not feasible:
            return False, None, snapshot

        _, selected_node = min(feasible, key=lambda item: item[0])
        return True, selected_node, snapshot


    def feasible_nodes(self, cpu_m, memory_mib):
        """Return every Ready node that can fit the requested resources."""
        snapshot = self.node_snapshot()
        feasible = []

        for node in snapshot:
            cpu_total = float(node["cpu_total"])
            mem_total = float(node["mem_total"])

            if cpu_total <= 0 or mem_total <= 0:
                continue

            if (
                float(node["cpu_free"]) >= float(cpu_m)
                and float(node["mem_free"]) >= float(memory_mib)
            ):
                cpu_residual = (
                    float(node["cpu_free"]) - float(cpu_m)
                ) / cpu_total
                mem_residual = (
                    float(node["mem_free"]) - float(memory_mib)
                ) / mem_total

                feasible.append({
                    **node,
                    "eq6_score": cpu_residual - mem_residual,
                })

        return feasible


if __name__ == "__main__":
    checker = NodeCapacityChecker()
    for node in checker.node_snapshot():
        print(
            f'{node["node"]}: '
            f'free CPU={node["cpu_free"]:.0f}m, '
            f'free memory={node["mem_free"]:.0f}Mi'
        )
