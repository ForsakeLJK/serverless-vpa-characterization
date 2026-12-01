// Feed a fixed stream into the VPA 1.7.1 container model and target estimator.
package main

import (
	"encoding/json"
	"fmt"
	"k8s.io/autoscaler/vertical-pod-autoscaler/pkg/recommender/logic"
	"k8s.io/autoscaler/vertical-pod-autoscaler/pkg/recommender/model"
	"os"
	"time"
)

type sample struct {
	Timestamp time.Time
	Bytes     int64
}

func targets(samples []sample, scale time.Duration) []model.ResourceAmount {
	interval := 15 * time.Minute * scale
	model.InitializeAggregationsConfig(model.NewAggregationsConfig(interval, 8, interval, 24*time.Hour, model.DefaultOOMBumpUpRatio, model.DefaultOOMMinBumpUp))
	aggregate := model.NewAggregateContainerState()
	container := model.NewContainerState(nil, aggregate)
	recommender := logic.CreatePodResourceRecommender(logic.RecommendationConfig{
		TargetMemoryPercentile: .90, LowerBoundMemoryPercentile: .5, UpperBoundMemoryPercentile: .95,
		SafetyMarginFraction: .15, PodMinMemoryMb: 250, ConfidenceIntervalMemory: interval, ConfidenceIntervalCPU: interval,
	})
	result := make([]model.ResourceAmount, 0, len(samples))
	origin := samples[0].Timestamp
	for _, s := range samples {
		stamp := origin.Add(s.Timestamp.Sub(origin) * scale)
		if !container.AddSample(&model.ContainerUsageSample{MeasureStart: stamp, Resource: model.ResourceMemory, Usage: model.ResourceAmount(s.Bytes)}) {
			panic("invalid sample")
		}
		rec := recommender.GetRecommendedPodResources(model.ContainerNameToAggregateStateMap{"function": aggregate})
		result = append(result, rec["function"].Target[model.ResourceMemory])
	}
	return result
}
func main() {
	var samples []sample
	if err := json.NewDecoder(os.Stdin).Decode(&samples); err != nil {
		panic(err)
	}
	if len(samples) == 0 {
		panic("empty history")
	}
	a, b := targets(samples, 1), targets(samples, 96)
	fmt.Println("timestamp,working_set_bytes,accelerated_target_bytes,upstream_target_bytes")
	for i, s := range samples {
		fmt.Printf("%s,%d,%d,%d\n", s.Timestamp.Format(time.RFC3339Nano), s.Bytes, a[i], b[i])
	}
}
