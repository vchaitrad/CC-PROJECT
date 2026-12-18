package main

import (
	"context"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"syscall"

	v1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/tools/clientcmd"
	"k8s.io/klog/v2"
)

func resourceRequest(pod *v1.Pod) (milliCPU int64, memMi int64) {
	for _, c := range pod.Spec.Containers {
		req := c.Resources.Requests
		if cpu := req.Cpu(); cpu != nil {
			milliCPU += cpu.MilliValue()
		}
		if mem := req.Memory(); mem != nil {
			memMi += mem.Value() / 1024 / 1024
		}
	}
	for _, c := range pod.Spec.InitContainers {
		req := c.Resources.Requests
		if cpu := req.Cpu(); cpu != nil {
			if v := cpu.MilliValue(); v > milliCPU {
				milliCPU = v
			}
		}
		if mem := req.Memory(); mem != nil {
			if v := mem.Value() / 1024 / 1024; v > memMi {
				memMi = v
			}
		}
	}
	return milliCPU, memMi
}

func eq6Score(nodeCPUMilli, reqCPU int64, nodeMemMi, reqMem int64) float64 {
	cpuFree := nodeCPUMilli - reqCPU
	memFree := nodeMemMi - reqMem
	cpuResidual := float64(cpuFree) / float64(nodeCPUMilli)
	memResidual := float64(memFree) / float64(nodeMemMi)
	return cpuResidual - memResidual
}

func main() {
	kubeConfig := flag.String("kubeconfig", "", "path to kubeconfig")
	masterURL := flag.String("master", "", "master URL")
	schedulerName := flag.String("scheduler-name", "rfds-scheduler", "scheduler name to handle")
	flag.Parse()

	loadingRules := clientcmd.NewDefaultClientConfigLoadingRules()
	if *kubeConfig != "" {
		loadingRules.ExplicitPath = *kubeConfig
	}
	config, err := clientcmd.NewNonInteractiveDeferredLoadingClientConfig(loadingRules, &clientcmd.ConfigOverrides{}).ClientConfig()
	if err != nil {
		panic(err)
	}
	if *masterURL != "" {
		config.Host = *masterURL
	}

	clientset, err := kubernetes.NewForConfig(config)
	if err != nil {
		panic(err)
	}

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)
	go func() {
		<-sigCh
		cancel()
	}()

	klog.InfoS("Starting RFDS custom scheduler", "schedulerName", *schedulerName)

	watcher, err := clientset.CoreV1().Pods("").Watch(ctx, metav1.ListOptions{
		FieldSelector: fmt.Sprintf("spec.schedulerName=%s,status.phase=Pending", *schedulerName),
	})
	if err != nil {
		panic(err)
	}
	defer watcher.Stop()

	klog.InfoS("Watching for pending pods", "schedulerName", *schedulerName)

	for {
		select {
		case <-ctx.Done():
			klog.InfoS("Scheduler shutting down")
			return
		case event, ok := <-watcher.ResultChan():
			if !ok {
				klog.InfoS("Watch channel closed")
				return
			}
			pod, ok := event.Object.(*v1.Pod)
			if !ok {
				continue
			}
			klog.InfoS("Got pending pod", "pod", pod.Name, "namespace", pod.Namespace)

			nodes, err := clientset.CoreV1().Nodes().List(ctx, metav1.ListOptions{})
			if err != nil {
				klog.ErrorS(err, "Failed to list nodes")
				continue
			}

			reqCPU, reqMem := resourceRequest(pod)

			bestNode := ""
			bestScore := 1e9

			for _, node := range nodes.Items {
				nodeCPU, _ := node.Status.Allocatable.Cpu().AsInt64()
				nodeMem, _ := node.Status.Allocatable.Memory().AsInt64()
				nodeCPUMilli := nodeCPU * 1000
				nodeMemMi := nodeMem / 1024 / 1024

				if nodeCPUMilli < reqCPU || nodeMemMi < reqMem {
					continue
				}

				score := eq6Score(nodeCPUMilli, reqCPU, nodeMemMi, reqMem)
				if score < bestScore {
					bestScore = score
					bestNode = node.Name
				}
			}

			if bestNode == "" {
				klog.InfoS("No feasible node for pod", "pod", pod.Name)
				continue
			}

			binding := &v1.Binding{
				ObjectMeta: metav1.ObjectMeta{
					Name:      pod.Name,
					Namespace: pod.Namespace,
				},
				Target: v1.ObjectReference{
					Kind: "Node",
					Name: bestNode,
				},
			}
			err = clientset.CoreV1().Pods(pod.Namespace).Bind(ctx, binding, metav1.CreateOptions{})
			if err != nil {
				klog.ErrorS(err, "Failed to bind pod", "pod", pod.Name, "node", bestNode)
				continue
			}
			klog.InfoS("Bound pod to node", "pod", pod.Name, "node", bestNode, "score", bestScore)
		}
	}
}
