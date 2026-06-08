package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"math/rand"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"runtime/debug"
	"strings"
	"sync/atomic"
	"time"
	"unsafe"

	"golang.org/x/sys/unix"
)

// ================= 基础静态配置 =================

const (
	MonitorPath   = "/store"
	TargetCUrl    = "http://10.94.99.153/svc/upload_batch"
	ProjectKey    = "log_system"
	ServerName    = "my_log_agent"

	MaxBatchSize  = 300
	FlushInterval = 2 * time.Second
	MaxQueueSize  = 10000
	WorkerNum     = 2
)

// ===== 熔断控制 =====

var networkHealthy int32 = 1
const FailureThreshold = 5

// ===== 数据结构 =====

type LogItem struct {
	ServerName   string `json:"server_name"`
	FileName     string `json:"file_name"`
	PN           string `json:"pn"`
	SN           string `json:"sn"`
	LogTime      string `json:"log_time"`
	Status       string `json:"status"`
	Stage        string `json:"stage"`
	RelativePath string `json:"relative_path"`
	ShareName    string `json:"share_name"`
}

type UploadPayload struct {
	ProjectKey string    `json:"project_key"`
	Items      []LogItem `json:"items"`
}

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

var pathChannel = make(chan string, MaxQueueSize)
var totalParsed int64
var totalDropped int64
var rootName string

// 防护 HTTP 客户端物理锁死连接上限
var client = &http.Client{
	Timeout: 5 * time.Second,
	Transport: &http.Transport{
		MaxIdleConns:        50,
		MaxIdleConnsPerHost: 10,
		MaxConnsPerHost:     20,
		IdleConnTimeout:     30 * time.Second,
	},
}

var rePNStandard = regexp.MustCompile(`^[123][A-Z0-9]{10}$`)
var reStemSplit = regexp.MustCompile(`[_.-]`)
// 用于降级解析首行时间的全局正则（适配 2026-06-01 19:35:00 或 2026/06/01 19:35:00）
var reLogTimeExtract = regexp.MustCompile(`\d{4}[-/]\d{2}[-/]\d{2}\s+\d{2}:\d{2}:\d{2}`)

// 动态配置存储
var (
	globalConfig      Config
	parsedPatterns    []ParsedPattern
	firstLevelAllowed = make(map[string]bool)
	pnParentsMap      = make(map[string]bool)
	blockListMap      = make(map[string]bool)
)

// ===== 启动初始化 =====

func init() {
	rootName = filepath.Base(strings.TrimRight(MonitorPath, "/\\"))
	loadConfig()
	go startWorkers()
	go printStats()
}

func loadConfig() {
	configPath := "./config.json"
	file, err := os.Open(configPath)
	if err != nil {
		fmt.Fprintf(os.Stderr, "CRITICAL: Failed to open config.json: %v\n", err)
		os.Exit(1)
	}
	defer file.Close()

	decoder := json.NewDecoder(file)
	if err := decoder.Decode(&globalConfig); err != nil {
		fmt.Fprintf(os.Stderr, "CRITICAL: Failed to parse config.json: %v\n", err)
		os.Exit(1)
	}

	// 预解析模式以获得极致的匹配性能
	for _, pattern := range globalConfig.Patterns {
		upperPattern := strings.ToUpper(pattern)
		parts := strings.Split(upperPattern, "/")
		parsedPatterns = append(parsedPatterns, ParsedPattern{Parts: parts})
		if len(parts) > 0 {
			firstLevelAllowed[parts[0]] = true
		}
	}
	for _, p := range globalConfig.PnParentFolders {
		pnParentsMap[strings.ToUpper(p)] = true
	}
	for _, b := range globalConfig.BlockList {
		blockListMap[strings.ToLower(b)] = true
	}
	fmt.Println("[INIT] config.json 动态配置完美重载成功！")
}

// ===== FANOTIFY 主流程 =====

func main() {
	fd, err := unix.FanotifyInit(unix.FAN_CLASS_NOTIF, unix.O_RDONLY)
	if err != nil {
		fmt.Println("fanotify error:", err)
		return
	}
	defer unix.Close(fd)

	mask := uint64(unix.FAN_CLOSE_WRITE)
	err = unix.FanotifyMark(fd, unix.FAN_MARK_ADD|unix.FAN_MARK_MOUNT, mask, -1, MonitorPath)
	if err != nil {
		fmt.Println("mark error:", err)
		return
	}

	var buf [65536]byte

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
		for pos+unix.FanotifyEventMetadataLen <= n {
			meta := (*unix.FanotifyEventMetadata)(unsafe.Pointer(&buf[pos]))
			evtFd := meta.Fd

			// 安全护栏：内核黏包残缺防御
			if int(meta.EventLen) < unix.FanotifyEventMetadataLen || pos+int(meta.EventLen) > n {
				if evtFd >= 0 && evtFd != unix.FAN_NOFD {
					_ = unix.Close(int(evtFd))
				}
				pos = n
				break
			}

			if evtFd >= 0 && evtFd != unix.FAN_NOFD {
				handleEvent(evtFd)
			}

			pos += int(meta.EventLen)
		}
	}
}

func handleEvent(fileFd int32) {
	defer unix.Close(int(fileFd))

	path, err := os.Readlink(fmt.Sprintf("/proc/self/fd/%d", fileFd))
	if err != nil {
		return
	}

	if !strings.HasSuffix(path, ".log") && !strings.HasSuffix(path, ".txt") {
		return
	}

	select {
	case pathChannel <- path:
	default:
		atomic.AddInt64(&totalDropped, 1)
	}
}

// ===== Worker =====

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

func runWorker(id int) {
	batch := make([]LogItem, 0, MaxBatchSize)
	ticker := time.NewTicker(FlushInterval)
	defer ticker.Stop()

	failCount := 0

	for {
		// 动态熔断检查
		if atomic.LoadInt32(&networkHealthy) == 0 {
			if len(batch) > 0 {
				atomic.AddInt64(&totalDropped, int64(len(batch)))
				batch = batch[:0]
			}

			sleep := 5*time.Minute + time.Duration(rand.Intn(60))*time.Second
			fmt.Println("worker", id, "sleeping", sleep)
			time.Sleep(sleep)

			atomic.StoreInt32(&networkHealthy, 1)
			failCount = 0
			continue
		}

		select {
		case path := <-pathChannel:
			item := parsePath(path)
			if item == nil {
				continue
			}

			batch = append(batch, *item)

			if len(batch) >= MaxBatchSize {
				if !sendWithRetry(batch) {
					failCount++
					if failCount >= FailureThreshold {
						atomic.StoreInt32(&networkHealthy, 0)
					}
				} else {
					failCount = 0
				}
				batch = batch[:0]
			}

		case <-ticker.C:
			if len(batch) > 0 {
				if !sendWithRetry(batch) {
					failCount++
					if failCount >= FailureThreshold {
						atomic.StoreInt32(&networkHealthy, 0)
					}
				} else {
					failCount = 0
				}
				batch = batch[:0]
			}
		}
	}
}

// ===== 路径匹配 =====
func parsePath(path string) *LogItem {
	standardPath := filepath.ToSlash(path)
	fileName := filepath.Base(standardPath)

	// 1. 黑名单拦截
	pathLower := strings.ToLower(standardPath)
	for blockKeyword := range blockListMap {
		if strings.Contains(pathLower, blockKeyword) {
			return nil
		}
	}

	// 2. 解析 SN
	name := strings.TrimSuffix(fileName, filepath.Ext(fileName))
	splits := reStemSplit.Split(name, -1)
	if len(splits) <= 1 {
		return nil
	}
	hasValidNumber := false
	for _, p := range splits[1:] {
		if len(p) >= 4 && isNumeric(p) {
			hasValidNumber = true
			break
		}
	}
	if !hasValidNumber {
		return nil
	}
	sn := strings.ToUpper(splits[0])

	// 3. 时间判定
	var logTime string
	var stat unix.Stat_t
	if err := unix.Stat(path, &stat); err == nil {
		mtimeSec := stat.Mtime.Sec
		mtimeDt := time.Unix(mtimeSec, 0)
		currentYear := time.Now().Year()

		if mtimeDt.Year() >= 2010 && mtimeDt.Year() <= currentYear {
			logTime = mtimeDt.Format("2006-01-02 15:04:05")
		} else {
			logTime = getFastTime(path)
		}
	} else {
		logTime = time.Now().Format("2006-01-02 15:04:05")
	}

	// 4. 计算相对路径层级切片
	cleanSubPath := strings.TrimPrefix(standardPath, filepath.ToSlash(MonitorPath))
	cleanSubPath = strings.Trim(cleanSubPath, "/")
	if cleanSubPath == "" {
		return nil
	}
	relParts := strings.Split(cleanSubPath, "/")

	relPartsUpper := make([]string, len(relParts))
	for i, v := range relParts {
		relPartsUpper[i] = strings.ToUpper(v)
	}

	// 5. Depth == 0 初步拦截
	if len(relPartsUpper) > 0 {
		firstDir := relPartsUpper[0]
		isPn := firstLevelAllowed["PN"] && rePNStandard.MatchString(firstDir)
		isKeyword := firstLevelAllowed[firstDir] && firstDir != "PN"
		if !(isPn || isKeyword) {
			return nil
		}
	}

	// 6. 滑动窗口匹配
	matchSuccess := false
	filePatternLen := len(relPartsUpper) - 1

LoopPatterns:
	for _, pattern := range parsedPatterns {
		pLen := len(pattern.Parts)
		if filePatternLen < pLen {
			continue
		}
		for i := 0; i <= filePatternLen-pLen; i++ {
			subParts := relPartsUpper[i : i+pLen]
			match := true
			for idx, target := range pattern.Parts {
				if target == "PN" {
					if !rePNStandard.MatchString(subParts[idx]) {
						match = false
						break
					}
				} else {
					if target != subParts[idx] {
						match = false
						break
					}
				}
			}
			if match {
				matchSuccess = true
				break LoopPatterns
			}
		}
	}

	if !matchSuccess {
		return nil
	}

	// 7. 动态PN继承
	pn := "UNKNOWN"
	for i := 0; i < len(relPartsUpper)-1; i++ {
		dirUpper := relPartsUpper[i]
		if i == 0 {
			if firstLevelAllowed["PN"] && rePNStandard.MatchString(dirUpper) {
				pn = dirUpper
			}
		} else {
			parentDir := relPartsUpper[i-1]
			if pnParentsMap[parentDir] {
				pn = dirUpper
			} else if rePNStandard.MatchString(dirUpper) {
				pn = dirUpper
			}
		}
	}

	// 8. Stage
	stage := "BFT"
	pathStrUpper := strings.ToUpper(standardPath)
	pathPartsSet := make(map[string]bool)
	normalizedStr := strings.ReplaceAll(pathStrUpper, "\\", "/")
	normalizedStr = strings.ReplaceAll(normalizedStr, "_", "/")
	for _, p := range strings.Split(normalizedStr, "/") {
		pathPartsSet[p] = true
	}
	for _, s := range globalConfig.ValidStages {
		if pathPartsSet[s] {
			stage = s
			break
		}
	}

	// 9. Status
	status := "PASS"
	for _, st := range globalConfig.ValidStatus {
		if strings.Contains(pathStrUpper, "/"+st+"/") || strings.Contains(pathStrUpper, "_"+st+"_") {
			status = st
			break
		}
	}

	atomic.AddInt64(&totalParsed, 1)

	return &LogItem{
		ServerName:   ServerName,
		FileName:     fileName,
		PN:           pn,
		SN:           sn,
		LogTime:      logTime,
		Status:       status,
		Stage:        stage,
		RelativePath: rootName + "/" + cleanSubPath,
		ShareName:    rootName,
	}
}

func isNumeric(s string) bool {
	for _, r := range s {
		if r < '0' || r > '9' {
			return false
		}
	}
	return true
}

func getFastTime(path string) string {
	file, err := os.Open(path)
	if err != nil {
		return time.Now().Format("2006-01-02 15:04:05")
	}
	defer file.Close()

	scanner := bufio.NewScanner(file)
	lineCount := 0
	for scanner.Scan() && lineCount < 2 {
		line := scanner.Text()
		if found := reLogTimeExtract.FindString(line); found != "" {
			normalized := strings.ReplaceAll(found, "/", "-")
			return normalized
		}
		lineCount++
	}

	return time.Now().Format("2006-01-02 15:04:05")
}

// ===== HTTP =====

func sendWithRetry(items []LogItem) bool {
	data, _ := json.Marshal(UploadPayload{
		ProjectKey: ProjectKey,
		Items:      items,
	})

	for i := 1; i <= 3; i++ {
		if executePost(data) {
			return true
		}
		time.Sleep(time.Duration(i*2) * time.Second)
	}

	atomic.AddInt64(&totalDropped, int64(len(items)))
	return false
}

func executePost(data []byte) bool {
	resp, err := client.Post(TargetCUrl, "application/json", bytes.NewBuffer(data))
	if err != nil {
		return false
	}
	defer resp.Body.Close()

	io.Copy(io.Discard, resp.Body)
	return resp.StatusCode == 200
}

// ===== 统计 =====

func printStats() {
	for {
		time.Sleep(30 * time.Second)
		fmt.Printf("[STAT] queue=%d parsed=%d dropped=%d\n",
			len(pathChannel),
			atomic.LoadInt64(&totalParsed),
			atomic.LoadInt64(&totalDropped))
	}
}