package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"math/rand"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"runtime/debug"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unsafe"

	"golang.org/x/sys/unix"
)

// ===== debug config =====
var (
	DEBUG            bool
	DEBUG_SHOW_FILES bool
	DEBUG_FILE_LIMIT = 20
)

// ===== runtime stats =====
var (
	watchCount  int64
	lastParsed  int64
	lastDropped int64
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
	TargetCUrl    = "http://10.94.99.153/svc/upload_batch"
	ReportIPUrl   = "http://10.94.99.153/svc/report_ip"
	MaxBatchSize  = 1000
	FlushInterval = 2 * time.Second
	MaxQueueSize  = 10000
	WorkerNum     = 2
)

const FailureThreshold = 5

// ===== 数据结构 =====

type LogItem struct {
	ServerName   string `json:"server_name"`
	FileName     string `json:"file_name"`
	PN           string `json:"pn"`
	SN           string `json:"sn"`
	FixtureID    string `json:"fixture_id"`
	LogTime      string `json:"log_time"`
	Status       string `json:"status"`
	ErrorCode    string `json:"error_code,omitempty"`
	Stage        string `json:"stage"`
	RelativePath string `json:"relative_path"`
	ShareName    string `json:"share_name"`
}

type UploadPayload struct {
	ProjectKey string    `json:"project_key"`
	Items      []LogItem `json:"items"`
}

type IPReportPayload struct {
	ProjectKey string `json:"project_key"`
	ServerName string `json:"server_name"`
	IP         string `json:"ip"`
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

// ===== 新增：防抖去重缓存（5分钟窗口 + 自动清理） =====
var (
	cacheMutex   sync.Mutex
	processedMap = make(map[string]time.Time)
)

func shouldSkipDuplicateEvent(fullPath string) bool {
	cacheMutex.Lock()
	defer cacheMutex.Unlock()

	now := time.Now()

	for k, t := range processedMap {
		if now.Sub(t) > 10*time.Minute {
			delete(processedMap, k)
		}
	}

	key := filepath.ToSlash(fullPath)
	if lastTime, exists := processedMap[key]; exists {
		if now.Sub(lastTime) < 5*time.Minute {
			return true
		}
	}

	processedMap[key] = now
	return false
}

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

var reStemSplit = regexp.MustCompile(`[_.-]`)

// 用于降级解析首行时间的全局正则（适配 2026-06-01 19:35:00 或 2026/06/01 19:35:00）
var reLogTimeExtract = regexp.MustCompile(`\d{4}[-/]\d{2}[-/]\d{2}\s+\d{2}:\d{2}:\d{2}`)
var reFixtureID = regexp.MustCompile(`(?i)FixtureID\s*=\s*([A-Za-z0-9_-]+)`)
var reFixtureIDCSV = regexp.MustCompile(`"Fixture ID","[^"]*","([A-Za-z0-9_-]+)"`)

// FAIL 日志错误码提取与主干裁剪正则
var (
	reLinuxFT      = regexp.MustCompile(`linux_ft=\[([^\]]+)\]`)
	reDetailsSplit = regexp.MustCompile(`(?i)\bdetails(?:\s+as\s+below)?\s*:.*$`)
	reKVMeasure    = regexp.MustCompile(`(?i)\b(?:exp|get|expected|actual)\s*[:=]\s*[^,\];]+`)
	reMultiSpace   = regexp.MustCompile(`\s+`)
)

// 动态配置存储
var (
	globalConfig      Config
	parsedPatterns    []ParsedPattern
	firstLevelAllowed = make(map[string]bool)
	pnParentsMap      = make(map[string]bool)
	blockListMap      = make(map[string]bool)
)

// ===== 启动初始化 =====
func isPN(s string) bool {
	if len(s) != 11 {
		return false
	}

	if s[0] < '1' || s[0] > '3' {
		return false
	}

	for i := 1; i < 11; i++ {
		c := s[i]
		if !(c >= 'A' && c <= 'Z' || c >= '0' && c <= '9') {
			return false
		}
	}

	return true
}

func initialize() {
	DEBUG = *argDebug
	DEBUG_SHOW_FILES = *argDebug
	rootName = filepath.Base(strings.TrimRight(*argDir, "/\\"))
	loadConfig()
	reportIP()
	go startIPReporter()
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
	err = unix.FanotifyMark(fd, unix.FAN_MARK_ADD|unix.FAN_MARK_MOUNT, mask, -1, *argDir)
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
		for pos+int(unsafe.Sizeof(unix.FanotifyEventMetadata{})) <= n {
			meta := (*unix.FanotifyEventMetadata)(unsafe.Pointer(&buf[pos]))
			evtFd := meta.Fd

			if int(meta.Event_len) < int(unsafe.Sizeof(unix.FanotifyEventMetadata{})) || pos+int(meta.Event_len) > n {
				if evtFd >= 0 && evtFd != unix.FAN_NOFD {
					_ = unix.Close(int(evtFd))
				}
				pos = n
				break
			}

			if evtFd >= 0 && evtFd != unix.FAN_NOFD {
				handleEvent(evtFd)
			}

			pos += int(meta.Event_len)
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

	if shouldSkipDuplicateEvent(path) {
		if DEBUG {
			debugLog("[DUPLICATE SKIP] %s", path)
		}
		return
	}

	debugWatch(path)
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
						sleep := time.Duration(30+rand.Intn(30)) * time.Second
						time.Sleep(sleep)
						failCount = 0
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
						sleep := time.Duration(30+rand.Intn(30)) * time.Second
						time.Sleep(sleep)
						failCount = 0
					}
				} else {
					failCount = 0
				}
				batch = batch[:0]
			}
		}
	}
}

func extractFixtureID(path string) string {
	file, err := os.Open(path)
	if err != nil {
		return ""
	}
	defer file.Close()
	scanner := bufio.NewScanner(file)
	buf := make([]byte, 0, 256*1024)
	scanner.Buffer(buf, 1024*1024)
	for i := 0; i < 10 && scanner.Scan(); i++ {
		line := strings.TrimSpace(scanner.Text())
		if m := reFixtureID.FindStringSubmatch(line); len(m) > 1 {
			return m[1]
		}
		if m := reFixtureIDCSV.FindStringSubmatch(line); len(m) > 1 {
			return m[1]
		}
	}
	return ""
}

func extractErrorCodeIfFail(path string, status string) string {
	if !strings.EqualFold(strings.TrimSpace(status), "FAIL") {
		return ""
	}

	file, err := os.Open(path)
	if err != nil {
		return ""
	}
	defer file.Close()

	scanner := bufio.NewScanner(file)
	buf := make([]byte, 0, 256*1024)
	scanner.Buffer(buf, 2*1024*1024)

	for scanner.Scan() {
		line := scanner.Text()
		m := reLinuxFT.FindStringSubmatch(line)
		if len(m) < 2 {
			continue
		}
		code := normalizeFailSnippet(m[1])
		if code != "" {
			return code
		}
	}
	return ""
}

func normalizeFailSnippet(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		return ""
	}

	// 1. 丢掉 Details 及之后内容
	s = reDetailsSplit.ReplaceAllString(s, "")
	// 2. 丢掉 EXP=/GET=/exp: 对比尾巴
	s = reKVMeasure.ReplaceAllString(s, "")
	// 3. 清理尾部标点与多余空白
	s = strings.TrimRight(s, " ,;:-")
	s = reMultiSpace.ReplaceAllString(s, " ")
	s = strings.TrimSpace(s)

	// 4. 超过 64 字符走 主干 + 8 位哈希兜底，确保落在 varchar(100) 内
	runes := []rune(s)
	if len(runes) > 64 {
		sum := sha256.Sum256([]byte(s))
		hash8 := strings.ToUpper(hex.EncodeToString(sum[:4]))
		prefix := strings.TrimRight(string(runes[:54]), " ,;:-_")
		return prefix + "#" + hash8
	}
	return s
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
		mtimeSec := stat.Mtim.Sec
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
	cleanSubPath := strings.TrimPrefix(standardPath, filepath.ToSlash(*argDir))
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
		isPn := firstLevelAllowed["PN"] && isPN(firstDir)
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
					if !isPN(subParts[idx]) {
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
			if firstLevelAllowed["PN"] && isPN(dirUpper) {
				pn = dirUpper
			}
		} else {
			parentDir := relPartsUpper[i-1]
			if pnParentsMap[parentDir] {
				pn = dirUpper
			} else if isPN(dirUpper) {
				pn = dirUpper
			}
		}
	}

	// 8. Stage
	pathStrUpper := strings.ToUpper(standardPath)
	stage := "BFT"
	normalizedStr := strings.ReplaceAll(pathStrUpper, "\\", "/")
	normalizedStr = strings.ReplaceAll(normalizedStr, "_", "/")

	for _, s := range globalConfig.ValidStages {
		if strings.Contains(normalizedStr, "/"+s+"/") ||
			strings.HasPrefix(normalizedStr, s+"/") ||
			strings.HasSuffix(normalizedStr, "/"+s) {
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

	// 10. FixtureID检查
	fixtureID := extractFixtureID(path)
	if fixtureID == "" {
		if DEBUG {
			debugLog("[SKIP NO FIXTURE] %s", path)
		}
		return nil
	}

	// 11. 仅在 FAIL 时提取归一化/裁剪后的 error_code
	errorCode := extractErrorCodeIfFail(path, status)
	if DEBUG && errorCode != "" {
		debugLog("[ERR CODE] %s -> %s", fileName, errorCode)
	}

	atomic.AddInt64(&totalParsed, 1)

	return &LogItem{
		ServerName:   *argName,
		FileName:     fileName,
		PN:           pn,
		SN:           sn,
		FixtureID:    fixtureID,
		LogTime:      logTime,
		Status:       status,
		ErrorCode:    errorCode,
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
		ProjectKey: *argProjectKey,
		Items:      items,
	})

	for i := 1; i <= 3; i++ {
		if executePost(data) {
			debugLog("[UPLOAD] batch=%d", len(items))

			if DEBUG_SHOW_FILES {
				limit := len(items)
				if limit > DEBUG_FILE_LIMIT {
					limit = DEBUG_FILE_LIMIT
				}
				for i := 0; i < limit; i++ {
					debugLog("  - %s", items[i].FileName)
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
	payload := IPReportPayload{
		ProjectKey: *argProjectKey,
		ServerName: *argName,
		IP:         "",
	}
	data, err := json.Marshal(payload)
	if err != nil {
		return
	}
	resp, err := client.Post(
		ReportIPUrl,
		"application/json",
		bytes.NewBuffer(data),
	)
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

	io.Copy(io.Discard, resp.Body)
	return resp.StatusCode == 200
}

// ===== 统计 =====
func printStats() {
	for {
		time.Sleep(30 * time.Second)

		p := atomic.LoadInt64(&totalParsed)
		d := atomic.LoadInt64(&totalDropped)

		if p != lastParsed || d != lastDropped {
			fmt.Printf("[STAT] queue=%d parsed=%d dropped=%d\n",
				len(pathChannel), p, d)
			lastParsed = p
			lastDropped = d
		}
	}
}