package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"math/rand"
	"net/http"
	"runtime/debug"
	"sync/atomic"
	"time"
)

type UploadPayload struct {
	ProjectKey string    `json:"project_key"`
	Items      []LogItem `json:"items"`
}

type IPReportPayload struct {
	ProjectKey string `json:"project_key"`
	ServerName string `json:"server_name"`
	IP         string `json:"ip"`
}

var client = &http.Client{
	Timeout: 5 * time.Second,
	Transport: &http.Transport{
		MaxIdleConns:        50,
		MaxIdleConnsPerHost: 10,
		MaxConnsPerHost:     20,
		IdleConnTimeout:     30 * time.Second,
	},
}

func startWorkers() {
	for i := 0; i < WorkerNum; i++ {
		go senderWorker(i)
	}
}

func senderWorker(id int) {
	for {
		func() {
			defer func() {
				if r := recover(); r != nil {
					fmt.Printf("[PANIC] worker %d: %v\n%s\n", id, r, debug.Stack())
				}
			}()
			runWorker(id)
		}()
		time.Sleep(3 * time.Second)
	}
}

func flushBatch(batch []LogItem, failCount *int) {
	if len(batch) == 0 {
		return
	}
	if !sendWithRetry(batch) {
		*failCount++
		if *failCount >= FailureThreshold {
			time.Sleep(time.Duration(30+rand.Intn(30)) * time.Second)
			*failCount = 0
		}
		return
	}
	*failCount = 0
}

func runWorker(id int) {
	_ = id
	batch := make([]LogItem, 0, MaxBatchSize)
	ticker := time.NewTicker(FlushInterval)
	defer ticker.Stop()

	failCount := 0

	for {
		select {
		case path := <-pathChannel:
			item := parsePath(path)
			if item == nil {
				continue
			}
			batch = append(batch, *item)
			if len(batch) >= MaxBatchSize {
				flushBatch(batch, &failCount)
				batch = batch[:0]
			}
		case <-ticker.C:
			if len(batch) > 0 {
				flushBatch(batch, &failCount)
				batch = batch[:0]
			}
		}
	}
}

func sendWithRetry(items []LogItem) bool {
	data, err := json.Marshal(UploadPayload{
		ProjectKey: *argProjectKey,
		Items:      items,
	})
	if err != nil {
		atomic.AddInt64(&totalDropped, int64(len(items)))
		return false
	}

	for i := 1; i <= 3; i++ {
		if executePost(data) {
			debugLog("[UPLOAD] batch=%d", len(items))
			if DEBUG_SHOW_FILES {
				limit := len(items)
				if limit > DEBUG_FILE_LIMIT {
					limit = DEBUG_FILE_LIMIT
				}
				for j := 0; j < limit; j++ {
					debugLog("  - %s", items[j].FileName)
				}
				if len(items) > DEBUG_FILE_LIMIT {
					debugLog("  ... (%d more)", len(items)-DEBUG_FILE_LIMIT)
				}
			}
			return true
		}
		time.Sleep(time.Duration(i*2) * time.Second)
	}

	atomic.AddInt64(&totalDropped, int64(len(items)))
	return false
}

func reportIP() {
	data, err := json.Marshal(IPReportPayload{
		ProjectKey: *argProjectKey,
		ServerName: *argName,
		IP:         "",
	})
	if err != nil {
		return
	}
	resp, err := client.Post(ReportIPUrl, "application/json", bytes.NewBuffer(data))
	if err != nil {
		fmt.Printf("[WARN] IP report failed: %v\n", err)
		return
	}
	defer resp.Body.Close()
	if resp.StatusCode == 200 {
		fmt.Printf("[INFO] IP reported successfully: %s\n", *argName)
	}
}

func startIPReporter() {
	for {
		reportIP()
		time.Sleep(30 * time.Minute)
	}
}

func executePost(data []byte) bool {
	resp, err := client.Post(TargetCUrl, "application/json", bytes.NewBuffer(data))
	if err != nil {
		return false
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, resp.Body)
	return resp.StatusCode == 200
}