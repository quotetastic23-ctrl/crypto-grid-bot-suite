#!/bin/bash
# start-all.sh — Start all 9 bots with auto-restart
# ==================================================
# Usage: ./start-all.sh
#        ./start-all.sh stop  # Stop all bots

set -e

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="$BASE_DIR/logs"
PID_DIR="$LOG_DIR/pids"

# Create log directories
mkdir -p "$LOG_DIR"
mkdir -p "$PID_DIR"

# Bot definitions (name, directory, log file)
declare -a BOTS=(
    "grid-bot:bybit-grid-bot:data/grid.log"
    "grid-fib:bybit-grid-fib:data/grid.log"
    "grid-trend:bybit-grid-trend:data/grid.log"
    "grid-atr:bybit-grid-atr:data/grid.log"
    "grid-log:bybit-grid-log:data/grid.log"
    "grid-bb:bybit-grid-bb:data/grid.log"
    "grid-rsi:bybit-grid-rsi:data/grid.log"
    "grid-regime:bybit-grid-regime:data/grid.log"
    "grid-paired:bybit-grid-paired:data/grid.log"
    "grid-funding:bybit-grid-funding:data/grid.log"
    "grid-anticorr:bybit-grid-anticorr:data/grid.log"
)

# Colors for output
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

log_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

log_success() {
    echo -e "${GREEN}[OK]${NC} $1"
}

log_warn() {
    echo -e "${YELLOW}[WARN]${NC} $1"
}

log_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# Function to check if bot is running
check_bot() {
    local name=$1
    local pid_file="$PID_DIR/$name.pid"
    
    if [ -f "$pid_file" ]; then
        local pid=$(cat "$pid_file")
        if ps -p "$pid" > /dev/null 2>&1; then
            return 0  # Running
        fi
    fi
    return 1  # Not running
}

# Function to start a single bot with auto-restart
start_bot() {
    local name=$1
    local dir=$2
    local logfile=$3
    local bot_dir="$BASE_DIR/$dir"
    local out_log="$LOG_DIR/$name-out.log"
    local err_log="$LOG_DIR/$name-err.log"
    local pid_file="$PID_DIR/$name.pid"
    
    if check_bot "$name"; then
        log_warn "$name is already running (PID: $(cat "$pid_file"))"
        return 0
    fi
    
    log_info "Starting $name..."
    
    # Create auto-restart wrapper script
    local wrapper="$LOG_DIR/$name-wrapper.sh"
    cat > "$wrapper" << EOF
#!/bin/bash
while true; do
    echo "[$(date)] Starting $name..." >> "$out_log"
    cd "$bot_dir" && python3 bot.py >> "$out_log" 2>> "$err_log"
    exit_code=\$?
    echo "[$(date)] $name exited with code \$exit_code, restarting in 5s..." >> "$out_log"
    sleep 5
done
EOF
    chmod +x "$wrapper"
    
    # Start the wrapper in background
    nohup bash "$wrapper" > /dev/null 2>&1 &
    local pid=$!
    
    # Save PID
    echo "$pid" > "$pid_file"
    
    sleep 1
    if ps -p "$pid" > /dev/null 2>&1; then
        log_success "$name started (PID: $pid)"
        return 0
    else
        log_error "$name failed to start!"
        return 1
    fi
}

# Function to stop a bot
stop_bot() {
    local name=$1
    local pid_file="$PID_DIR/$name.pid"
    
    if [ -f "$pid_file" ]; then
        local pid=$(cat "$pid_file")
        if ps -p "$pid" > /dev/null 2>&1; then
            log_info "Stopping $name (PID: $pid)..."
            kill "$pid" 2>/dev/null || true
            # Also kill any child python processes
            pkill -f "python3.*$name" 2>/dev/null || true
            rm -f "$pid_file"
            log_success "$name stopped"
        else
            rm -f "$pid_file"
            log_warn "$name was not running"
        fi
    else
        log_warn "$name is not running"
    fi
}

# Function to show status
show_status() {
    echo ""
    echo "=========================================="
    echo "         BOT STATUS"
    echo "=========================================="
    printf "%-20s %-10s %s\n" "Bot" "Status" "PID"
    echo "------------------------------------------"
    
    local running=0
    local stopped=0
    
    for bot_def in "${BOTS[@]}"; do
        IFS=':' read -r name dir logfile <<< "$bot_def"
        local pid_file="$PID_DIR/$name.pid"
        
        if check_bot "$name"; then
            local pid=$(cat "$pid_file")
            printf "%-20s ${GREEN}%-10s${NC} %s\n" "$name" "RUNNING" "$pid"
            ((running++))
        else
            printf "%-20s ${RED}%-10s${NC} %s\n" "$name" "STOPPED" "-"
            ((stopped++))
        fi
    done
    
    echo "------------------------------------------"
    echo -e "Total: ${GREEN}$running running${NC}, ${RED}$stopped stopped${NC}"
    echo ""
    echo "Dashboard: python3 dashboard.py"
    echo "Logs: tail -f logs/*-out.log"
    echo "=========================================="
}

# Main functions
start_all() {
    echo "=========================================="
    echo "   STARTING ALL 9 TRADING BOTS"
    echo "=========================================="
    echo ""
    
    local started=0
    local failed=0
    
    for bot_def in "${BOTS[@]}"; do
        IFS=':' read -r name dir logfile <<< "$bot_def"
        if start_bot "$name" "$dir" "$logfile"; then
            ((started++))
        else
            ((failed++))
        fi
        sleep 0.5
    done
    
    echo ""
    echo "=========================================="
    echo "   STARTUP COMPLETE"
    echo "=========================================="
    log_success "$started bots started"
    if [ $failed -gt 0 ]; then
        log_error "$failed bots failed"
    fi
    echo ""
    
    # Show status after a delay
    sleep 2
    show_status
}

git_backup() {
    cd "$BASE_DIR"
    if git rev-parse --git-dir > /dev/null 2>&1; then
        local timestamp=$(date '+%Y-%m-%d %H:%M:%S')
        git add -A > /dev/null 2>&1
        if ! git diff --cached --quiet; then
            git commit -m "auto-backup: $timestamp" > /dev/null 2>&1
            log_success "Git backup gespeichert ($timestamp)"
        else
            log_info "Keine Änderungen für Git-Backup"
        fi
    fi
}

stop_all() {
    echo "=========================================="
    echo "   STOPPING ALL BOTS"
    echo "=========================================="
    echo ""

    # Auto-backup before stopping
    git_backup

    for bot_def in "${BOTS[@]}"; do
        IFS=':' read -r name dir logfile <<< "$bot_def"
        stop_bot "$name"
    done
    
    # Clean up any remaining python processes
    pkill -f "python3.*bybit.*bot.py" 2>/dev/null || true
    
    echo ""
    log_success "All bots stopped"
}

restart_all() {
    stop_all
    sleep 2
    start_all
}

# Command handling
case "${1:-start}" in
    start)
        start_all
        ;;
    stop)
        stop_all
        ;;
    restart)
        restart_all
        ;;
    status)
        show_status
        ;;
    dashboard)
        cd "$BASE_DIR" && python3 dashboard.py
        ;;
    logs)
        echo "Showing recent logs from all bots..."
        for bot_def in "${BOTS[@]}"; do
            IFS=':' read -r name dir logfile <<< "$bot_def"
            echo ""
            echo "=== $name ==="
            tail -n 5 "$LOG_DIR/$name-out.log" 2>/dev/null || echo "No log yet"
        done
        ;;
    *)
        echo "Usage: $0 [start|stop|restart|status|dashboard|logs]"
        echo ""
        echo "Commands:"
        echo "  start     - Start all 9 bots with auto-restart"
        echo "  stop      - Stop all bots"
        echo "  restart   - Restart all bots"
        echo "  status    - Show bot status"
        echo "  dashboard - Open live dashboard"
        echo "  logs      - Show recent logs"
        exit 1
        ;;
esac
