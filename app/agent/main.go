package main

import (
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"time"
	"unsafe"

	"golang.org/x/sys/unix"
)

// ===== 命令行参数定义 =====
var (
	argDir        = flag.String("dir", "/store", "monitor directory(default: /store)")
	argName       = flag.String("name", getHostname(), "server name (default: hostname)")
	argProjectKey = flag.String("project_key", "log_system", "Target project database: log_system (BFT) or ict_log_system (ICT)")
	argDebug      = flag.Bool("debug", false, "enable debug log (default: false)")
)

func getHostname() string {
	hostname, err := os.Hostname()
	if err != nil {
		return "my_log_agent"
	}
	return hostname
}

// ================= 基础静态配置 =================

const (
	TargetCUrl       = "http://10.94.99.153/svc/upload_batch"
	ReportIPUrl      = "http://10.94.99.153/svc/report_ip"
	MaxBatchSize     = 1000
	FlushInterval    = 2 * time.Second
	MaxQueueSize     = 10000
	WorkerNum        = 2
	FailureThreshold = 5
)

type Config struct {
	Patterns        []string `json:"patterns"`
	PnParentFolders []string `json:"pn_parent_folders"`
	ValidStages     []string `json:"valid_stages"`
	ValidStatus     []string `json:"valid_status"`
	BlockList       []string `json:"block_list"`
}

type ParsedPattern struct {
	Parts []string
}

// ===== 全局变量 =====
var (
	pathChannel  = make(chan string, MaxQueueSize)
	totalParsed  int64
	totalDropped int64
	lastParsed   int64
	lastDropped  int64
	rootName     string
	cleanRootDir string
)

func initialize() {
	DEBUG = *argDebug
	DEBUG_SHOW_FILES = *argDebug
	cleanRootDir = filepath.ToSlash(filepath.Clean(*argDir))
	rootName = filepath.Base(cleanRootDir)
	loadConfig()
	reportIP()
	go startIPReporter()
	go startWorkers()
	go printStats()
}

func loadConfig() {
	file, err := os.Open("./config.json")
	if err != nil {
		fmt.Fprintf(os.Stderr, "CRITICAL: Failed to open config.json: %v\n", err)
		os.Exit(1)
	}
	defer file.Close()

	if err := decodeConfig(file); err != nil {
		fmt.Fprintf(os.Stderr, "CRITICAL: Failed to parse config.json: %v\n", err)
		os.Exit(1)
	}
	fmt.Println("[INIT] config.json loading Success!")
}

// ===== FANOTIFY 主流程 =====

func main() {
	flag.Parse()
	initialize()

	fd, err := unix.FanotifyInit(unix.FAN_CLASS_NOTIF, unix.O_RDONLY)
	if err != nil {
		fmt.Println("fanotify error:", err)
		return
	}
	defer unix.Close(fd)

	mask := uint64(unix.FAN_CLOSE_WRITE)
	if err := unix.FanotifyMark(fd, unix.FAN_MARK_ADD|unix.FAN_MARK_MOUNT, mask, -1, *argDir); err != nil {
		fmt.Println("mark error:", err)
		return
	}

	var buf [65536]byte
	metaSize := int(unsafe.Sizeof(unix.FanotifyEventMetadata{}))

	for {
		n, err := unix.Read(fd, buf[:])
		if err != nil {
			if err == unix.EINTR || err == unix.EAGAIN {
				time.Sleep(5 * time.Millisecond)
				continue
			}
			time.Sleep(100 * time.Millisecond)
			continue
		}

		pos := 0
		for pos+metaSize <= n {
			meta := (*unix.FanotifyEventMetadata)(unsafe.Pointer(&buf[pos]))
			evtFd := meta.Fd
			evtLen := int(meta.Event_len)

			if evtLen < metaSize || pos+evtLen > n {
				if evtFd >= 0 && evtFd != unix.FAN_NOFD {
					_ = unix.Close(int(evtFd))
				}
				break
			}

			if evtFd >= 0 && evtFd != unix.FAN_NOFD {
				handleEvent(evtFd)
			}
			pos += evtLen
		}
	}
}

func handleEvent(fileFd int32) {
	defer unix.Close(int(fileFd))

	path, err := os.Readlink(fmt.Sprintf("/proc/self/fd/%d", fileFd))
	if err != nil {
		return
	}

	ext := strings.ToLower(filepath.Ext(path))
	if ext != ".log" && ext != ".txt" {
		return
	}

	if shouldSkipDuplicateEvent(path) {
		debugLog("[DUPLICATE SKIP] %s", path)
		return
	}

	debugWatch(path)
	select {
	case pathChannel <- path:
	default:
		atomic.AddInt64(&totalDropped, 1)
	}
}

func printStats() {
	for {
		time.Sleep(30 * time.Second)
		p := atomic.LoadInt64(&totalParsed)
		d := atomic.LoadInt64(&totalDropped)
		if p != lastParsed || d != lastDropped {
			fmt.Printf("[STAT] queue=%d parsed=%d dropped=%d\n", len(pathChannel), p, d)
			lastParsed = p
			lastDropped = d
		}
	}
}