package main

import (
	"path/filepath"
	"sync"
	"time"
)

var (
	cacheMutex   sync.Mutex
	processedMap = make(map[string]time.Time)
	lastCleanup  time.Time
)

func shouldSkipDuplicateEvent(fullPath string) bool {
	now := time.Now()
	key := filepath.ToSlash(filepath.Clean(fullPath))

	cacheMutex.Lock()
	defer cacheMutex.Unlock()

	if lastCleanup.IsZero() || now.Sub(lastCleanup) >= time.Minute {
		for k, t := range processedMap {
			if now.Sub(t) > 10*time.Minute {
				delete(processedMap, k)
			}
		}
		lastCleanup = now
	}

	if lastTime, exists := processedMap[key]; exists && now.Sub(lastTime) < 5*time.Minute {
		return true
	}

	processedMap[key] = now
	return false
}