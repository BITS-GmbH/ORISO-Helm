"""Render the ZooKeeper heap and memory on Dev and Pre-Dev.

ZooKeeper starts with -Xms equal to -Xmx (ZOO_HEAP_SIZE, in MiB), so the whole
heap is resident from the start. The memory request must cover the heap plus
the JVM's own memory, or the scheduler places pods on a node that cannot hold
them.
"""

import unittest

from render_signoz_dev_observability_test import by_key, env, render


# Metaspace, code cache, thread stacks and buffers. Measured on Dev,
# 2026-12-09: 1137 MiB resident with a 1024 MiB heap.
JVM_OVERHEAD_MIB = 113


def mebibytes(quantity):
    units = {"Mi": 1, "Gi": 1024}
    return int(quantity[:-2]) * units[quantity[-2:]]


def rendered_zookeeper(*overlays):
    workload = by_key(render(*overlays))[("StatefulSet", "caritas-zookeeper")]
    container = workload["spec"]["template"]["spec"]["containers"][0]
    return env(workload), container["resources"]


class ZooKeeperResourcesTest(unittest.TestCase):
    def test_dev_heap_and_memory(self):
        variables, resources = rendered_zookeeper("values-dev.yaml")
        self.assertEqual(variables["ZOO_HEAP_SIZE"], "256")
        self.assertEqual(resources["requests"]["memory"], "384Mi")
        self.assertEqual(resources["limits"]["memory"], "512Mi")

    def test_no_jvm_flag_overrides_the_heap(self):
        # jvmFlags with -Xmx or -Xms would silently replace ZOO_HEAP_SIZE.
        variables, _ = rendered_zookeeper("values-dev.yaml")
        self.assertNotIn("-Xm", variables.get("JVMFLAGS") or "")

    def test_request_covers_the_resident_heap(self):
        variables, resources = rendered_zookeeper("values-dev.yaml")
        request = mebibytes(resources["requests"]["memory"])
        limit = mebibytes(resources["limits"]["memory"])
        self.assertGreaterEqual(request, int(variables["ZOO_HEAP_SIZE"]) + JVM_OVERHEAD_MIB)
        self.assertGreaterEqual(limit, request)

    def test_pre_dev_inherits_dev(self):
        self.assertEqual(rendered_zookeeper("values-dev.yaml", "values-pre-dev.yaml"),
                         rendered_zookeeper("values-dev.yaml"))


if __name__ == "__main__":
    unittest.main()
