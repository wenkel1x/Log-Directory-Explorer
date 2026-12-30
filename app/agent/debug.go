package main

import (
	"fmt"
	"sync/atomic"
)

var (
	DEBUG            bool
	DEBUG_SHOW_FILES bool
	DEBUG_FILE_LIMIT = 20
	watchCount       int64
)

func debugLog(format string, a ...interface{}) {
	if DEBUG {
		fmt.Printf(format+"\n", a...)
	}
}

func debugWatch(path string) {
	if !DEBUG {
		return
	}
	n := atomic.AddInt64(&watchCount, 1)
	if n%50 == 0 {
		fmt.Printf("[WATCH] %s\n", path)
	}
}