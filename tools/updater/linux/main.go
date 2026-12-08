// Linux update helper for Wisc, implementing the same handoff/journal/ack
// protocol as tools/updater/Program.cs without external runtime dependencies.
package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
)

type Identity struct {
	PID     int    `json:"pid"`
	Started string `json:"started"`
}

type Handoff struct {
	Schema      int      `json:"schema"`
	OperationID string   `json:"operation_id"`
	Nonce       string   `json:"nonce"`
	AppDir      string   `json:"app_dir"`
	AppImage    string   `json:"appimage"`
	Mode        string   `json:"mode"`
	Scope       string   `json:"scope"`
	OldVersion  string   `json:"old_version"`
	NewVersion  string   `json:"new_version"`
	Package     string   `json:"package"`
	PackageHash string   `json:"package_hash"`
	Staging     string   `json:"staging"`
	BundleRoot  string   `json:"bundle_root"`
	StatePath   string   `json:"state_path"`
	Launcher    Identity `json:"launcher"`
}

type Entry struct {
	Size   int64  `json:"size"`
	SHA256 string `json:"sha256"`
}

type Inventory struct {
	Schema  int              `json:"schema"`
	Version string           `json:"version"`
	Files   map[string]Entry `json:"files"`
}

type FileAction struct {
	Path     string `json:"path"`
	OldFile  *Entry `json:"old_file,omitempty"`
	NewFile  *Entry `json:"new_file,omitempty"`
	BackedUp bool   `json:"backed_up"`
	Installed bool  `json:"installed"`
}

type Journal struct {
	Schema      int          `json:"schema"`
	OperationID string       `json:"operation_id"`
	Phase       string       `json:"phase"`
	Actions     []FileAction `json:"actions"`
}

type Ack struct {
	OperationID string   `json:"operation_id"`
	Nonce       string   `json:"nonce"`
	Version     string   `json:"version"`
	Process     Identity `json:"process"`
}

var bundleNames = []string{"Wisc", "Gr8Launcher"}

func readJSON(filePath string, target any) error {
	info, err := os.Stat(filePath)
	if err != nil {
		return err
	}
	if info.Size() > 16*1024*1024 {
		return errors.New("the update record is too large")
	}
	raw, err := os.ReadFile(filePath)
	if err != nil {
		return err
	}
	raw = []byte(strings.TrimPrefix(string(raw), "\xef\xbb\xbf"))
	return json.Unmarshal(raw, target)
}

func writeAtomicJSON(filePath string, value any) error {
	if err := os.MkdirAll(filepath.Dir(filePath), 0o755); err != nil {
		return err
	}
	data, err := json.MarshalIndent(value, "", "  ")
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(filePath), ".wisc-upd-*.tmp")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	defer os.Remove(tmpName)
	if _, err := tmp.Write(data); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Sync(); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmpName, filePath)
}

func safeRelativePath(root, rel string) (string, error) {
	if rel == "" || strings.Contains(rel, "\\") || strings.Contains(rel, ":") || strings.HasPrefix(rel, "/") {
		return "", fmt.Errorf("unsafe update path: %s", rel)
	}
	cleaned := path.Clean(rel)
	if cleaned != rel || cleaned == "." || strings.HasPrefix(cleaned, "..") {
		return "", fmt.Errorf("unsafe update path: %s", rel)
	}
	joined := filepath.Join(root, filepath.FromSlash(rel))
	absRoot, err := filepath.Abs(root)
	if err != nil {
		return "", err
	}
	absJoined, err := filepath.Abs(joined)
	if err != nil {
		return "", err
	}
	if absJoined != absRoot && !strings.HasPrefix(absJoined, absRoot+string(filepath.Separator)) {
		return "", fmt.Errorf("path escapes application folder: %s", rel)
	}
	return joined, nil
}

func sha256File(filePath string) (string, int64, error) {
	f, err := os.Open(filePath)
	if err != nil {
		return "", 0, err
	}
	defer f.Close()
	h := sha256.New()
	n, err := io.Copy(h, f)
	if err != nil {
		return "", 0, err
	}
	return hex.EncodeToString(h.Sum(nil)), n, nil
}

func matchesEntry(filePath string, entry *Entry) bool {
	if entry == nil {
		return false
	}
	info, err := os.Lstat(filePath)
	if err != nil || !info.Mode().IsRegular() || info.Size() != entry.Size {
		return false
	}
	sum, _, err := sha256File(filePath)
	return err == nil && strings.EqualFold(sum, entry.SHA256)
}

func loadManifest(root, expectedVersion string) (*Inventory, error) {
	var inv Inventory
	if err := readJSON(filepath.Join(root, "bundle-manifest.json"), &inv); err != nil {
		return nil, fmt.Errorf("could not read bundle inventory: %w", err)
	}
	if inv.Schema != 1 || inv.Files == nil || len(inv.Files) > 30000 {
		return nil, errors.New("bundle inventory is invalid")
	}
	if expectedVersion != "" && inv.Version != expectedVersion {
		return nil, fmt.Errorf("bundle version %s does not match expected %s", inv.Version, expectedVersion)
	}
	if _, ok := inv.Files["VERSION"]; !ok {
		return nil, errors.New("bundle inventory missing VERSION")
	}
	if _, ok := inv.Files["updater"]; !ok {
		return nil, errors.New("bundle inventory missing updater")
	}
	return &inv, nil
}

func verifyManifest(root string, inv *Inventory) error {
	for rel, entry := range inv.Files {
		target, err := safeRelativePath(root, rel)
		if err != nil {
			return err
		}
		e := entry
		if !matchesEntry(target, &e) {
			return fmt.Errorf("verification failed for %s", rel)
		}
	}
	return nil
}

func launcherExecutable(inv *Inventory) (string, error) {
	var found []string
	for _, name := range bundleNames {
		if _, ok := inv.Files[name]; ok {
			found = append(found, name)
		}
	}
	if len(found) != 1 {
		return "", errors.New("bundle has no unique launcher executable")
	}
	return found[0], nil
}

func processAlive(id Identity) bool {
	if id.PID <= 0 {
		return false
	}
	current, err := processIdentity(id.PID)
	if err != nil {
		return false
	}
	return current.Started == id.Started
}

func waitForExit(id Identity, timeout time.Duration) error {
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		if !processAlive(id) {
			return nil
		}
		time.Sleep(150 * time.Millisecond)
	}
	return errors.New("launcher did not exit in time")
}

func moveFile(src, dst string, mode os.FileMode) error {
	if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
		return err
	}
	if err := os.Rename(src, dst); err == nil {
		if mode != 0 {
			_ = os.Chmod(dst, mode)
		}
		return nil
	}
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	if mode == 0 {
		if info, statErr := in.Stat(); statErr == nil {
			mode = info.Mode().Perm()
		} else {
			mode = 0o644
		}
	}
	out, err := os.OpenFile(dst, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, mode)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		out.Close()
		return err
	}
	if err := out.Sync(); err != nil {
		out.Close()
		return err
	}
	if err := out.Close(); err != nil {
		return err
	}
	return os.Remove(src)
}

func validStaging(appDir, staging, operationID string) bool {
	if staging == "" || operationID == "" {
		return false
	}
	expected := filepath.Join(filepath.Dir(appDir), ".wisc-update-"+operationID)
	absStage, err1 := filepath.Abs(staging)
	absExp, err2 := filepath.Abs(expected)
	return err1 == nil && err2 == nil && absStage == absExp
}

type engine struct {
	handoffPath string
	operation   string
	backupDir   string
	payloadDir  string
	h           Handoff
	journal     Journal
}

func (e *engine) writeResult(status, message string) {
	_ = writeAtomicJSON(filepath.Join(e.operation, "result.json"), map[string]string{
		"status":  status,
		"message": message,
	})
}

func (e *engine) saveJournal(phase string) error {
	e.journal.Phase = phase
	return writeAtomicJSON(filepath.Join(e.operation, "journal.json"), e.journal)
}

func (e *engine) launch(withUpdateEnv bool) (*exec.Cmd, Identity, error) {
	rawVer, err := os.ReadFile(filepath.Join(e.h.AppDir, "VERSION"))
	if err != nil {
		return nil, Identity{}, err
	}
	ver := strings.TrimSpace(strings.TrimPrefix(string(rawVer), "\xef\xbb\xbf"))
	inv, err := loadManifest(e.h.AppDir, ver)
	if err != nil {
		return nil, Identity{}, err
	}
	exeName, err := launcherExecutable(inv)
	if err != nil {
		return nil, Identity{}, err
	}
	exePath, err := safeRelativePath(e.h.AppDir, exeName)
	if err != nil {
		return nil, Identity{}, err
	}
	_ = os.Chmod(exePath, 0o755)
	cmd := exec.Command(exePath)
	cmd.Dir = e.h.AppDir
	env := make([]string, 0, len(os.Environ())+4)
	for _, item := range os.Environ() {
		if strings.HasPrefix(item, "WISC_UPDATE_HANDOFF=") ||
			strings.HasPrefix(item, "WISC_UPDATE_NONCE=") ||
			strings.HasPrefix(item, "GR8_UPDATE_HANDOFF=") ||
			strings.HasPrefix(item, "GR8_UPDATE_NONCE=") {
			continue
		}
		env = append(env, item)
	}
	if withUpdateEnv {
		env = append(env,
			"WISC_UPDATE_HANDOFF="+e.handoffPath,
			"WISC_UPDATE_NONCE="+e.h.Nonce,
			"GR8_UPDATE_HANDOFF="+e.handoffPath,
			"GR8_UPDATE_NONCE="+e.h.Nonce,
		)
	}
	cmd.Env = env
	if err := cmd.Start(); err != nil {
		return nil, Identity{}, err
	}
	id, err := processIdentity(cmd.Process.Pid)
	if err != nil {
		id = Identity{PID: cmd.Process.Pid}
	}
	return cmd, id, nil
}

func (e *engine) awaitAck(cmd *exec.Cmd, launchedID Identity) error {
	ackPath := filepath.Join(e.operation, "ack.json")
	deadline := time.Now().Add(60 * time.Second)
	for time.Now().Before(deadline) {
		if !processAlive(launchedID) {
			return errors.New("the updated launcher closed before confirming startup")
		}
		if _, err := os.Stat(ackPath); err == nil {
			var ack Ack
			if err := readJSON(ackPath, &ack); err == nil {
				if ack.OperationID == e.h.OperationID &&
					ack.Nonce == e.h.Nonce &&
					ack.Version == e.h.NewVersion &&
					ack.Process.PID == launchedID.PID &&
					ack.Process.Started == launchedID.Started {
					return nil
				}
			}
		}
		time.Sleep(100 * time.Millisecond)
	}
	return errors.New("the updated launcher did not confirm startup in time")
}

func (e *engine) rollback() error {
	_ = e.saveJournal("rolling_back")
	for i := len(e.journal.Actions) - 1; i >= 0; i-- {
		act := e.journal.Actions[i]
		target, err := safeRelativePath(e.h.AppDir, act.Path)
		if err != nil {
			return err
		}
		saved, err := safeRelativePath(e.backupDir, act.Path)
		if err != nil {
			return err
		}
		if _, err := os.Stat(saved); err == nil {
			if !matchesEntry(saved, act.OldFile) {
				return fmt.Errorf("backup file failed verification: %s", act.Path)
			}
			if _, err := os.Stat(target); err == nil {
				if act.NewFile != nil && !matchesEntry(target, act.NewFile) {
					return fmt.Errorf("changed file requires manual recovery: %s", act.Path)
				}
				if err := os.Remove(target); err != nil {
					return err
				}
			}
			if err := moveFile(saved, target, 0); err != nil {
				return err
			}
		} else if act.OldFile != nil {
			if !matchesEntry(target, act.OldFile) {
				return fmt.Errorf("previous file could not be restored: %s", act.Path)
			}
		} else if _, err := os.Stat(target); err == nil {
			if act.NewFile != nil && !matchesEntry(target, act.NewFile) {
				return fmt.Errorf("new file changed and needs manual recovery: %s", act.Path)
			}
			if err := os.Remove(target); err != nil {
				return err
			}
		}
	}
	oldInv, err := loadManifest(e.h.AppDir, e.h.OldVersion)
	if err != nil {
		return err
	}
	if err := verifyManifest(e.h.AppDir, oldInv); err != nil {
		return err
	}
	return e.saveJournal("rolled_back")
}

func (e *engine) launchAppImage(withUpdateEnv bool) (*exec.Cmd, Identity, error) {
	if e.h.AppImage == "" {
		return nil, Identity{}, errors.New("missing AppImage path")
	}
	_ = os.Chmod(e.h.AppImage, 0o755)
	cmd := exec.Command(e.h.AppImage)
	cmd.Dir = filepath.Dir(e.h.AppImage)
	env := make([]string, 0, len(os.Environ())+4)
	for _, item := range os.Environ() {
		if strings.HasPrefix(item, "WISC_UPDATE_HANDOFF=") ||
			strings.HasPrefix(item, "WISC_UPDATE_NONCE=") ||
			strings.HasPrefix(item, "GR8_UPDATE_HANDOFF=") ||
			strings.HasPrefix(item, "GR8_UPDATE_NONCE=") ||
			strings.HasPrefix(item, "APPIMAGE=") ||
			strings.HasPrefix(item, "APPDIR=") ||
			strings.HasPrefix(item, "ARGV0=") {
			continue
		}
		env = append(env, item)
	}
	if withUpdateEnv {
		env = append(env,
			"WISC_UPDATE_HANDOFF="+e.handoffPath,
			"WISC_UPDATE_NONCE="+e.h.Nonce,
			"GR8_UPDATE_HANDOFF="+e.handoffPath,
			"GR8_UPDATE_NONCE="+e.h.Nonce,
		)
	}
	cmd.Env = env
	if err := cmd.Start(); err != nil {
		return nil, Identity{}, err
	}
	id, err := processIdentity(cmd.Process.Pid)
	if err != nil {
		id = Identity{PID: cmd.Process.Pid}
	}
	return cmd, id, nil
}

func (e *engine) applyAppImage() error {
	if e.h.AppImage == "" {
		return errors.New("missing AppImage path")
	}
	if err := waitForExit(e.h.Launcher, 30*time.Second); err != nil {
		return err
	}
	sum, _, err := sha256File(e.h.Package)
	if err != nil || !strings.EqualFold(sum, e.h.PackageHash) {
		return errors.New("downloaded AppImage failed integrity check")
	}
	backupPath := e.h.AppImage + ".bak"
	_ = os.Remove(backupPath)
	if err := moveFile(e.h.AppImage, backupPath, 0o755); err != nil {
		return err
	}
	if err := moveFile(e.h.Package, e.h.AppImage, 0o755); err != nil {
		_ = moveFile(backupPath, e.h.AppImage, 0o755)
		return err
	}
	cmd, launchedID, err := e.launchAppImage(true)
	if err != nil {
		_ = moveFile(backupPath, e.h.AppImage, 0o755)
		return err
	}
	if err := e.awaitAck(cmd, launchedID); err != nil {
		if cmd.Process != nil {
			_ = cmd.Process.Kill()
			_, _ = cmd.Process.Wait()
		}
		_ = moveFile(backupPath, e.h.AppImage, 0o755)
		return err
	}
	_ = os.Remove(backupPath)
	e.writeResult("succeeded", "Wisc was updated to v"+e.h.NewVersion+".")
	return nil
}

func (e *engine) applyDeb() error {
	if err := waitForExit(e.h.Launcher, 30*time.Second); err != nil {
		return err
	}
	sum, _, err := sha256File(e.h.Package)
	if err != nil || !strings.EqualFold(sum, e.h.PackageHash) {
		return errors.New("downloaded .deb package failed integrity check")
	}
	cmd := exec.Command("pkexec", "dpkg", "-i", e.h.Package)
	if out, err := cmd.CombinedOutput(); err != nil {
		msg := strings.TrimSpace(string(out))
		if msg == "" {
			msg = err.Error()
		}
		return fmt.Errorf("package installation was cancelled or failed: %s", msg)
	}
	newInv, err := loadManifest(e.h.AppDir, e.h.NewVersion)
	if err != nil {
		return err
	}
	if err := verifyManifest(e.h.AppDir, newInv); err != nil {
		return err
	}
	launched, launchedID, err := e.launch(true)
	if err != nil {
		return err
	}
	if err := e.awaitAck(launched, launchedID); err != nil {
		if launched.Process != nil {
			_ = launched.Process.Kill()
			_, _ = launched.Process.Wait()
		}
		return err
	}
	e.writeResult("succeeded", "Wisc was updated to v"+e.h.NewVersion+".")
	return nil
}

func verifyMacApp(appDir, expectedVersion string) (string, error) {
	contentsDir := filepath.Join(appDir, "Contents")
	macosDir := filepath.Join(contentsDir, "MacOS")
	version, err := os.ReadFile(filepath.Join(contentsDir, "Resources", "VERSION"))
	legacy := errors.Is(err, os.ErrNotExist)
	if legacy {
		version, err = os.ReadFile(filepath.Join(macosDir, "VERSION"))
	}
	if err != nil {
		return "", err
	}
	installedVersion := strings.TrimSpace(strings.TrimPrefix(string(version), "\xef\xbb\xbf"))
	if installedVersion == "" || (expectedVersion != "" && installedVersion != expectedVersion) {
		return "", errors.New("macOS bundle version does not match the expected version")
	}
	if legacy {
		inv, err := loadManifest(macosDir, installedVersion)
		if err != nil {
			return "", err
		}
		if err := verifyManifest(macosDir, inv); err != nil {
			return "", err
		}
		return launcherExecutable(inv)
	}
	for _, name := range []string{"Wisc", "updater"} {
		info, err := os.Lstat(filepath.Join(macosDir, name))
		if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0111 == 0 {
			return "", fmt.Errorf("macOS bundle is missing executable %s", name)
		}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	verify := exec.CommandContext(ctx, "/usr/bin/codesign", "--verify", "--all-architectures", "--deep", "--strict", appDir)
	if out, err := verify.CombinedOutput(); err != nil {
		return "", fmt.Errorf("macOS bundle signature verification failed: %w\n%s", err, strings.TrimSpace(string(out)))
	}
	return "Wisc", nil
}

func (e *engine) launchMacApp(exeName string, withUpdateEnv bool) (*exec.Cmd, Identity, error) {
	macosDir := filepath.Join(e.h.AppDir, "Contents", "MacOS")
	exePath, err := safeRelativePath(macosDir, exeName)
	if err != nil {
		return nil, Identity{}, err
	}
	_ = os.Chmod(exePath, 0o755)
	cmd := exec.Command(exePath)
	cmd.Dir = macosDir
	env := make([]string, 0, len(os.Environ())+4)
	for _, item := range os.Environ() {
		if strings.HasPrefix(item, "WISC_UPDATE_HANDOFF=") ||
			strings.HasPrefix(item, "WISC_UPDATE_NONCE=") ||
			strings.HasPrefix(item, "GR8_UPDATE_HANDOFF=") ||
			strings.HasPrefix(item, "GR8_UPDATE_NONCE=") {
			continue
		}
		env = append(env, item)
	}
	if withUpdateEnv {
		env = append(env,
			"WISC_UPDATE_HANDOFF="+e.handoffPath,
			"WISC_UPDATE_NONCE="+e.h.Nonce,
			"GR8_UPDATE_HANDOFF="+e.handoffPath,
			"GR8_UPDATE_NONCE="+e.h.Nonce,
		)
	}
	cmd.Env = env
	if err := cmd.Start(); err != nil {
		return nil, Identity{}, err
	}
	id, err := processIdentity(cmd.Process.Pid)
	if err != nil {
		id = Identity{PID: cmd.Process.Pid}
	}
	return cmd, id, nil
}

func (e *engine) applyMacApp() error {
	if !validStaging(e.h.AppDir, e.h.Staging, e.h.OperationID) {
		return errors.New("invalid update staging directory")
	}
	if err := waitForExit(e.h.Launcher, 30*time.Second); err != nil {
		return err
	}
	oldExe, err := verifyMacApp(e.h.AppDir, e.h.OldVersion)
	if err != nil {
		return err
	}
	newExe, err := verifyMacApp(e.payloadDir, e.h.NewVersion)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(e.backupDir, 0o755); err != nil {
		return err
	}
	backupApp := filepath.Join(e.backupDir, filepath.Base(e.h.AppDir))
	failedApp := filepath.Join(e.h.Staging, "failed.app")
	_ = os.RemoveAll(backupApp)
	_ = os.RemoveAll(failedApp)
	if err := os.Rename(e.h.AppDir, backupApp); err != nil {
		return err
	}
	if err := os.Rename(e.payloadDir, e.h.AppDir); err != nil {
		_ = os.Rename(backupApp, e.h.AppDir)
		return err
	}
	launched, launchedID, err := e.launchMacApp(newExe, true)
	if err != nil {
		_ = os.Rename(e.h.AppDir, failedApp)
		_ = os.Rename(backupApp, e.h.AppDir)
		return err
	}
	if err := e.awaitAck(launched, launchedID); err != nil {
		if launched.Process != nil {
			_ = launched.Process.Kill()
			_, _ = launched.Process.Wait()
		}
		_ = os.Rename(e.h.AppDir, failedApp)
		_ = os.Rename(backupApp, e.h.AppDir)
		_, _, _ = e.launchMacApp(oldExe, false)
		return err
	}
	e.writeResult("succeeded", "Wisc was updated to v"+e.h.NewVersion+".")
	_ = os.RemoveAll(e.h.Staging)
	return nil
}

func (e *engine) apply() error {
	if e.h.Mode == "appimage" {
		return e.applyAppImage()
	}
	if e.h.Mode == "deb" {
		return e.applyDeb()
	}
	if e.h.Mode == "macos_app" {
		return e.applyMacApp()
	}
	if e.h.Mode != "portable" {
		return errors.New("unsupported update mode")
	}
	if !validStaging(e.h.AppDir, e.h.Staging, e.h.OperationID) {
		return errors.New("invalid update staging directory")
	}
	if err := waitForExit(e.h.Launcher, 30*time.Second); err != nil {
		return err
	}
	oldInv, err := loadManifest(e.h.AppDir, e.h.OldVersion)
	if err != nil {
		return err
	}
	if err := verifyManifest(e.h.AppDir, oldInv); err != nil {
		return err
	}
	newInv, err := loadManifest(e.payloadDir, e.h.NewVersion)
	if err != nil {
		return err
	}
	if err := verifyManifest(e.payloadDir, newInv); err != nil {
		return err
	}

	allPathsMap := make(map[string]struct{}, len(oldInv.Files)+len(newInv.Files)+1)
	for k := range oldInv.Files {
		allPathsMap[k] = struct{}{}
	}
	for k := range newInv.Files {
		allPathsMap[k] = struct{}{}
	}
	allPaths := make([]string, 0, len(allPathsMap))
	for k := range allPathsMap {
		allPaths = append(allPaths, k)
	}
	sort.Strings(allPaths)

	actions := make([]FileAction, 0, len(allPaths)+1)
	for _, rel := range allPaths {
		var oldPtr, newPtr *Entry
		if v, ok := oldInv.Files[rel]; ok {
			copyV := v
			oldPtr = &copyV
		}
		if v, ok := newInv.Files[rel]; ok {
			copyV := v
			newPtr = &copyV
		}
		actions = append(actions, FileAction{Path: rel, OldFile: oldPtr, NewFile: newPtr})
	}
	// Include bundle-manifest.json at the end so rollback restores the old manifest too.
	if sum, size, err := sha256File(filepath.Join(e.h.AppDir, "bundle-manifest.json")); err == nil {
		if newSum, newSize, err := sha256File(filepath.Join(e.payloadDir, "bundle-manifest.json")); err == nil {
			actions = append(actions, FileAction{
				Path:    "bundle-manifest.json",
				OldFile: &Entry{Size: size, SHA256: sum},
				NewFile: &Entry{Size: newSize, SHA256: newSum},
			})
		}
	}

	e.journal = Journal{
		Schema:      1,
		OperationID: e.h.OperationID,
		Phase:       "prepared",
		Actions:     actions,
	}
	if err := e.saveJournal("swapping"); err != nil {
		return err
	}
	if err := os.MkdirAll(e.backupDir, 0o755); err != nil {
		return err
	}

	for i := range e.journal.Actions {
		act := &e.journal.Actions[i]
		target, err := safeRelativePath(e.h.AppDir, act.Path)
		if err != nil {
			_ = e.rollback()
			return err
		}
		if act.OldFile != nil {
			saved, err := safeRelativePath(e.backupDir, act.Path)
			if err != nil {
				_ = e.rollback()
				return err
			}
			if err := moveFile(target, saved, 0); err != nil {
				_ = e.rollback()
				return err
			}
			act.BackedUp = true
		}
		if act.NewFile != nil {
			src, err := safeRelativePath(e.payloadDir, act.Path)
			if err != nil {
				_ = e.rollback()
				return err
			}
			var mode os.FileMode
			if info, statErr := os.Stat(src); statErr == nil {
				mode = info.Mode().Perm()
			}
			if err := moveFile(src, target, mode); err != nil {
				_ = e.rollback()
				return err
			}
			act.Installed = true
		}
	}

	if err := verifyManifest(e.h.AppDir, newInv); err != nil {
		_ = e.rollback()
		return err
	}
	_ = e.saveJournal("awaiting_startup")

	cmd, launchedID, err := e.launch(true)
	if err != nil {
		_ = e.rollback()
		return err
	}
	if err := e.awaitAck(cmd, launchedID); err != nil {
		if cmd.Process != nil {
			_ = cmd.Process.Kill()
			_, _ = cmd.Process.Wait()
		}
		_ = e.rollback()
		return err
	}

	_ = e.saveJournal("succeeded")
	e.writeResult("succeeded", "Wisc was updated to v"+e.h.NewVersion+".")
	if validStaging(e.h.AppDir, e.h.Staging, e.h.OperationID) {
		_ = os.RemoveAll(e.h.Staging)
	}
	return nil
}

func (e *engine) recover() error {
	if e.h.Mode == "macos_app" {
		backupApp := filepath.Join(e.backupDir, filepath.Base(e.h.AppDir))
		failedApp := filepath.Join(e.h.Staging, "failed.app")
		if _, err := os.Stat(backupApp); err == nil {
			if _, err := os.Stat(e.h.AppDir); err == nil {
				_ = os.RemoveAll(failedApp)
				if err := os.Rename(e.h.AppDir, failedApp); err != nil {
					return err
				}
			}
			if err := os.Rename(backupApp, e.h.AppDir); err != nil {
				return err
			}
			e.writeResult("rolled_back", "Your previous launcher was restored after an interrupted update.")
		} else {
			e.writeResult("recovered", "The launcher is ready. Check for updates again when convenient.")
		}
		exeName, err := verifyMacApp(e.h.AppDir, "")
		if err != nil {
			return err
		}
		_, _, err = e.launchMacApp(exeName, false)
		return err
	}
	if e.h.Mode == "appimage" && e.h.AppImage != "" {
		backupPath := e.h.AppImage + ".bak"
		if _, err := os.Stat(backupPath); err == nil {
			if err := moveFile(backupPath, e.h.AppImage, 0o755); err != nil {
				return err
			}
			e.writeResult("rolled_back", "Your previous launcher was restored after an interrupted update.")
			_, _, err := e.launchAppImage(false)
			return err
		}
		e.writeResult("recovered", "The launcher is ready. Check for updates again when convenient.")
		_, _, err := e.launchAppImage(false)
		return err
	}
	journalPath := filepath.Join(e.operation, "journal.json")
	if e.h.Mode == "portable" {
		if _, err := os.Stat(journalPath); err == nil {
			if err := readJSON(journalPath, &e.journal); err != nil {
				return errors.New("recovery journal is unreadable")
			}
			if e.journal.Schema != 1 || e.journal.OperationID != e.h.OperationID {
				return errors.New("recovery journal is invalid")
			}
			if e.journal.Phase == "succeeded" {
				newInv, err := loadManifest(e.h.AppDir, e.h.NewVersion)
				if err != nil {
					return err
				}
				if err := verifyManifest(e.h.AppDir, newInv); err != nil {
					return err
				}
				e.writeResult("succeeded", "The update already completed.")
				_, _, err = e.launch(false)
				return err
			}
			if err := e.rollback(); err != nil {
				return err
			}
			e.writeResult("rolled_back", "Your previous launcher was restored after an interrupted update.")
			_, _, err := e.launch(false)
			return err
		}
	}
	rawVer, err := os.ReadFile(filepath.Join(e.h.AppDir, "VERSION"))
	if err != nil {
		return err
	}
	ver := strings.TrimSpace(strings.TrimPrefix(string(rawVer), "\xef\xbb\xbf"))
	inv, err := loadManifest(e.h.AppDir, ver)
	if err != nil {
		return err
	}
	if err := verifyManifest(e.h.AppDir, inv); err != nil {
		return err
	}
	e.writeResult("recovered", "The launcher is ready. Check for updates again when convenient.")
	_, _, err = e.launch(false)
	return err
}

func main() {
	if len(os.Args) != 3 || (os.Args[1] != "--apply" && os.Args[1] != "--recover") {
		fmt.Fprintln(os.Stderr, "Usage: updater (--apply|--recover) <handoff.json>")
		os.Exit(1)
	}
	modeFlag := os.Args[1]
	handoffPath, err := filepath.Abs(os.Args[2])
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	opDir := filepath.Dir(handoffPath)

	lockFile, err := os.OpenFile(filepath.Join(opDir, "updater.lock"), os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	defer lockFile.Close()
	if err := syscall.Flock(int(lockFile.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		fmt.Fprintln(os.Stderr, "Another updater instance is already running.")
		os.Exit(1)
	}
	defer syscall.Flock(int(lockFile.Fd()), syscall.LOCK_UN)

	selfID, err := processIdentity(os.Getpid())
	if err != nil {
		selfID = Identity{PID: os.Getpid()}
	}
	_ = writeAtomicJSON(filepath.Join(opDir, "ready.json"), map[string]any{
		"process": selfID,
		"pid":     strconv.Itoa(os.Getpid()),
	})

	var h Handoff
	if err := readJSON(handoffPath, &h); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	eng := &engine{
		handoffPath: handoffPath,
		operation:   opDir,
		backupDir:   filepath.Join(h.Staging, "backup"),
		payloadDir:  filepath.Join(h.Staging, "payload", h.BundleRoot),
		h:           h,
	}

	if modeFlag == "--recover" {
		err = eng.recover()
	} else {
		err = eng.apply()
	}
	if err != nil {
		eng.writeResult("failed", err.Error())
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
