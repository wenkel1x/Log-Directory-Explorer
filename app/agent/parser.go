package main

import (
	"bufio"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync/atomic"
	"time"

	"golang.org/x/sys/unix"
)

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

var (
	reStemSplit      = regexp.MustCompile(`[_.-]`)
	reLogTimeExtract = regexp.MustCompile(`\d{4}[-/]\d{2}[-/]\d{2}\s+\d{2}:\d{2}:\d{2}`)
	reFixtureID      = regexp.MustCompile(`(?i)FixtureID\s*=\s*([A-Za-z0-9_-]+)`)
	reFixtureIDCSV   = regexp.MustCompile(`"Fixture ID"\s*,\s*"[^"]*"\s*,\s*"([^"]+)"`)
	reLinuxFT        = regexp.MustCompile(`linux_ft=\[([^\]]+)\]`)

	globalConfig      Config
	parsedPatterns    []ParsedPattern
	firstLevelAllowed = make(map[string]bool)
	pnParentsMap      = make(map[string]bool)
	blockListMap      = make(map[string]bool)
)

func decodeConfig(r io.Reader) error {
	if err := json.NewDecoder(r).Decode(&globalConfig); err != nil {
		return err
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
	return nil
}

func isPN(s string) bool {
	if len(s) != 11 || s[0] < '1' || s[0] > '3' {
		return false
	}
	for i := 1; i < 11; i++ {
		c := s[i]
		if !((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) {
			return false
		}
	}
	return true
}

func isNumeric(s string) bool {
	for _, r := range s {
		if r < '0' || r > '9' {
			return false
		}
	}
	return true
}

func scanFileMeta(path string, needErrorCode bool) (fixtureID string, errorCode string) {
	file, err := os.Open(path)
	if err != nil {
		return "", ""
	}
	defer file.Close()

	scanner := bufio.NewScanner(file)
	buf := make([]byte, 0, 256*1024)
	scanner.Buffer(buf, 2*1024*1024)

	lineIdx := 0
	for scanner.Scan() {
		line := scanner.Text()
		if fixtureID == "" && lineIdx < 10 {
			trimmed := strings.TrimSpace(line)
			if m := reFixtureID.FindStringSubmatch(trimmed); len(m) > 1 {
				fixtureID = m[1]
			} else if m := reFixtureIDCSV.FindStringSubmatch(trimmed); len(m) > 1 {
				fixtureID = m[1]
			}
		}

		if needErrorCode && errorCode == "" {
			if m := reLinuxFT.FindStringSubmatch(line); len(m) > 1 {
				errorCode = normalizeFailSnippet(m[1])
			}
		}

		if fixtureID != "" && (!needErrorCode || errorCode != "") {
			break
		}
		if !needErrorCode && lineIdx >= 9 {
			break
		}
		lineIdx++
	}
	_ = scanner.Err()
	return fixtureID, errorCode
}

func normalizeFailSnippet(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		return ""
	}

	s = strings.ReplaceAll(s, "\r", " ")
	s = strings.ReplaceAll(s, "\n", " ")
	s = strings.TrimSpace(s)

	runes := []rune(s)
	if len(runes) > 250 {
		return string(runes[:250])
	}
	return s
}

func parsePath(path string) *LogItem {
	standardPath := filepath.ToSlash(filepath.Clean(path))
	fileName := filepath.Base(standardPath)

	pathLower := strings.ToLower(standardPath)
	for blockKeyword := range blockListMap {
		if strings.Contains(pathLower, blockKeyword) {
			return nil
		}
	}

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

	var logTime string
	var stat unix.Stat_t
	if err := unix.Stat(path, &stat); err == nil {
		mtimeDt := time.Unix(stat.Mtim.Sec, 0)
		currentYear := time.Now().Year()
		if mtimeDt.Year() >= 2010 && mtimeDt.Year() <= currentYear {
			logTime = mtimeDt.Format("2006-01-02 15:04:05")
		} else {
			logTime = getFastTime(path)
		}
	} else {
		logTime = time.Now().Format("2006-01-02 15:04:05")
	}

	cleanSubPath := strings.TrimPrefix(standardPath, cleanRootDir)
	cleanSubPath = strings.Trim(cleanSubPath, "/")
	if cleanSubPath == "" {
		return nil
	}
	relParts := strings.Split(cleanSubPath, "/")

	relPartsUpper := make([]string, len(relParts))
	for i, v := range relParts {
		relPartsUpper[i] = strings.ToUpper(v)
	}

	if len(relPartsUpper) > 0 {
		firstDir := relPartsUpper[0]
		isPn := firstLevelAllowed["PN"] && isPN(firstDir)
		isKeyword := firstLevelAllowed[firstDir] && firstDir != "PN"
		if !(isPn || isKeyword) {
			return nil
		}
	}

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
				} else if target != subParts[idx] {
					match = false
					break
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

	pn := "UNKNOWN"
	for i := 0; i < len(relPartsUpper)-1; i++ {
		dirUpper := relPartsUpper[i]
		if i == 0 {
			if firstLevelAllowed["PN"] && isPN(dirUpper) {
				pn = dirUpper
			}
		} else if pnParentsMap[relPartsUpper[i-1]] || isPN(dirUpper) {
			pn = dirUpper
		}
	}

	pathStrUpper := strings.ToUpper(standardPath)
	stage := "BFT"
	normalizedStr := strings.ReplaceAll(pathStrUpper, "_", "/")
	for _, s := range globalConfig.ValidStages {
		if strings.Contains(normalizedStr, "/"+s+"/") ||
			strings.HasPrefix(normalizedStr, s+"/") ||
			strings.HasSuffix(normalizedStr, "/"+s) {
			stage = s
			break
		}
	}

	status := "PASS"
	for _, st := range globalConfig.ValidStatus {
		if strings.Contains(pathStrUpper, "/"+st+"/") || strings.Contains(pathStrUpper, "_"+st+"_") {
			status = st
			break
		}
	}

	needErrorCode := strings.EqualFold(status, "FAIL")
	fixtureID, errorCode := scanFileMeta(path, needErrorCode)
	if fixtureID == "" {
		debugLog("[SKIP NO FIXTURE] %s", path)
		return nil
	}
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

func getFastTime(path string) string {
	file, err := os.Open(path)
	if err != nil {
		return time.Now().Format("2006-01-02 15:04:05")
	}
	defer file.Close()

	scanner := bufio.NewScanner(file)
	for i := 0; i < 2 && scanner.Scan(); i++ {
		if found := reLogTimeExtract.FindString(scanner.Text()); found != "" {
			return strings.ReplaceAll(found, "/", "-")
		}
	}
	return time.Now().Format("2006-01-02 15:04:05")
}