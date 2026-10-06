/**
 * 科学计数法清洗转换
 */
function formatLogContent(text) {
    if (!text) return '';
    var regex = /\|([+-]?\d+\.\d+[Ee][+-]?\d+)(?=[|{}])/g;
    return text.replace(regex, function(fullMatch, numStr) {
        var num = Number(numStr);
        var fixedNum = num.toFixed(10);
        var cleanNum = parseFloat(fixedNum).toString();
        return '|' + cleanNum;
    });
}

// 全局状态管理
let currentPage = 1;
let table = null;
$(document).ready(function() {
    const urlParams = new URLSearchParams(window.location.search);
    const sn = urlParams.get('s_sn');
    const pn = urlParams.get('s_pn');

    if (sn) $('#s_sn').val(sn);
    if (pn) $('#s_pn').val(pn);

    // 异步载入条件下拉项
    Promise.all([
        $.get('/api/get_years', { project_key: CURRENT_PROJECT_KEY }),
        $.get('/api/get_servers', { project_key: CURRENT_PROJECT_KEY })
    ]).then(([yearsRes, serversRes]) => {

        let yearOpts = '<option value="">All Years</option>';
        yearOpts += yearsRes.years.map(y => `<option value="${y}">${y}</option>`).join('');
        $('#s_year').html(yearOpts);

        let srvOpts = '<option value="">All Servers</option>';
        srvOpts += serversRes.servers.map(s => `<option value="${s}">${s}</option>`).join('');
        $('#s_machine').html(srvOpts);

        // 初始化表格布局
        initDataTable();

        // 统一注入所有事件监听
        bindSearchEvents();
    });
});

// 重置页码状态
function resetCursor() {
    currentPage = 1;
}

// 初始化 DataTable 配置
function initDataTable() {
    table = $('#logTable').DataTable({
        processing: true,
        serverSide: true,
        searching: false,
        ordering: false,

        ajax: function(data, callback) {
            let page = Math.floor(data.start / data.length) + 1;
            currentPage = page;

            let cleanSn = $('#s_sn').val()
                ? $('#s_sn').val().replace(/[\s,，;；\n\r\t]+/g, ',').replace(/^,|,$/g, '')
                : '';

            // 向后端发送标准分页请求
            $.post('/api/logs_hybrid', {
                project_key: CURRENT_PROJECT_KEY,
                start: data.start,
                length: data.length,
                draw: data.draw, // 将 DataTables 流水号传给后端
                s_year: $('#s_year').val(),
                s_machine: $('#s_machine').val(),
                s_pn: $('#s_pn').val(),
                s_status: $('#s_status').val(),
                s_stage: $('#s_stage').val(),
                s_sn: cleanSn
            }, function(res) {
                // 安全兜底防御检查
                let safeData = (res && res.data) ? res.data : [];
                let safeTotal = (res && res.recordsTotal) ? res.recordsTotal : 0;
                // 若后端返回异常导致缺少 draw，用请求时的流水号对齐，阻断死循环刷新
                let safeDraw = (res && res.draw) ? res.draw : data.draw;

                // if (res && res.mode === "batch" && safeData.length === 0) {
                //      alert("❌ No records found for all SNs.");
                // }

                if (res && res.mode === "batch" && res.missing_sns && res.missing_sns.length > 0) {
                    showMissingSnModal(res.missing_sns);
                    //let preview = res.missing_sns.slice(0, 10).join('\n');
                    //let msg = "⚠ Some SN(s) not found:\n\n" + preview;
                    //if (res.missing_sns.length > 10) {
                    //    msg += `\n\n... (${res.missing_sns.length - 10} more)`;
                    //}
                    //alert(msg);
                }
                // 回调给 DataTables，它会自动计算并渲染“下一页”和页码按钮
                callback({
                    draw: safeDraw,
                    data: safeData,
                    recordsTotal: safeTotal,
                    recordsFiltered: safeTotal
                });
            }).fail(function(xhr, textStatus, errorThrown) {
                console.error("请求日志接口失败:", textStatus, errorThrown);
                // 接口故障时立刻传空，不让前端卡在 Loading 状态
                callback({
                    draw: data.draw,
                    data: [],
                    recordsTotal: 0,
                    recordsFiltered: 0
                });
            });
        },

        columns: [
            {
                data: null,
                className: 'text-center',
                render: row => `<input type="checkbox" class="form-check-input row-checkbox border-secondary" data-server="${row.server}" data-path="${row.path}" style="cursor: pointer;">`
            },
            { data: 'log_time' },
            { data: 'server' },
            { data: 'pn' },
            { data: 'sn' },
            { data: 'stage' },
            {
                data: 'status',
                render: d => `<span class="badge bg-${d === 'PASS' ? 'success' : 'danger'}">${d}</span>`
            },
            {
                data: null,
                render: row => `
                    <div class="btn-group btn-group-sm">
                        <button type="button" class="btn btn-outline-primary py-0" onclick="openPreview('${row.server}', '${row.path}')">View</button>
                        <a href="/api/download/${row.server}/${row.path}?project_key=${CURRENT_PROJECT_KEY}" class="btn btn-outline-success py-0">
                            <i class="bi bi-download"></i>
                        </a>
                    </div>
                `
            }
        ],
        pageLength: 25,
        lengthMenu: [25, 50, 100, 200],
        dom: '<"top"l>rt<"bottom"ip><"clear">'
    });

    // 监听表格重绘：翻页或重置时自动清空表头的全选框并重置按钮状态
    table.on('draw', function() {
        $('#check_all').prop('checked', false);
        updateSelectedCount();
    });
}

// 控制批量打包下载按钮根据勾选数量的显隐与计数
function updateSelectedCount() {
    const count = $('.row-checkbox:checked').length;
    $('#selected_count').text(count);

    if (count > 0) {
        $('#btn_batch_download').fadeIn(200);
    } else {
        $('#btn_batch_download').fadeOut(200);
    }
}

// ==========================================
// 2. 核心功能与事件绑定函数
// ==========================================
function bindSearchEvents() {
    // 搜索按钮
    $('#btn_search').off('click').on('click', function() {
        resetCursor();
        table.page(0).draw(false);
    });

    // 重置按钮
    $('#btn_reset').off('click').on('click', function() {
        $('#searchForm')[0].reset();
        resetCursor();
        table.page(0).draw(false);
    });

    // 监控 SN 框清空事件
    $('#s_sn').on('input', function() {
        if (!this.value.trim()) resetCursor();
    });

    // 下拉选框变动联动自动搜索
    $('#searchForm').find('select').off('change').on('change', function() {
        $('#btn_search').click();
    });
    
    // 回车键快捷搜索
    $('#searchForm').find('input, textarea').off('keydown').on('keydown', function(e) {
        if (e.which === 13 && !e.shiftKey) {
            e.preventDefault();
            $('#btn_search').click();
        }
    });

    // 表头“全选 / 取消全选”事件处理
    $(document).off('change', '#check_all').on('change', '#check_all', function() {
        $('.row-checkbox').prop('checked', this.checked);
        updateSelectedCount();
    });

    // 行内单选框状态变化联动
    $(document).off('change', '.row-checkbox').on('change', '.row-checkbox', function() {
        if (!this.checked) {
            $('#check_all').prop('checked', false);
        } else {
            if ($('.row-checkbox:not(:checked)').length === 0) {
                $('#check_all').prop('checked', true);
            }
        }
        updateSelectedCount();
    });

    // 批量打包下载功能
    $('#btn_batch_download').off('click').on('click', function() {
        const btn = $(this);
        let files = [];

        $('.row-checkbox:checked').each(function() {
            files.push({
                server: $(this).data('server'),
                path: $(this).data('path')
            });
        });

        if (files.length === 0) return;

        btn.prop('disabled', true).html(`<span class="spinner-border spinner-border-sm"></span> Zipping...`);

        fetch('/api/batch_download', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_key: CURRENT_PROJECT_KEY,
                files: files
            })
        })
        .then(response => {
            if (!response.ok) throw new Error('Network file pack response failed');
            return response.blob();
        })
        .then(blob => {
            const url = window.URL.createObjectURL(blob);
            const a = document.createElement('a');
            const timeStr = new Date().toISOString().slice(0,16).replace(/[-T:]/g,"");
            a.href = url;
            a.download = `batch_logs_${timeStr}.zip`;
            document.body.appendChild(a);
            a.click();
            window.URL.revokeObjectURL(url);
            document.body.removeChild(a);
        })
        .catch(err => {
            alert("Batch download failed: " + err.message);
        })
        .finally(() => {
            btn.prop('disabled', false).html(
                `<i class="bi bi-file-earmark-zip"></i> Batch Download (<span id="selected_count">${$('.row-checkbox:checked').length}</span>)`
            );
        });
    });
    
    //SN缺失弹窗提示
    $(document).off('click', '#copyMissingSn').on('click', '#copyMissingSn', function () {
        const textarea = document.getElementById('missingSnContent');
        textarea.select();
        textarea.setSelectionRange(0, 999999);
        document.execCommand('copy');
        $(this).html('<i class="bi bi-check-lg"></i> Copied');
            setTimeout(() => {
                $(this).html('<i class="bi bi-clipboard"></i> Copy All');
            }, 1500);
    });
}

// 日志预览展示
function openPreview(server, path) {
    $('#previewModal').modal('show');
    if (path) {
        currentPreviewFilename = path.split('/').pop();
    } else {
        currentPreviewFilename = 'log_export.log';
    }
    let loadingTimer = setTimeout(() => {
        $('#previewContent').text("Loading...");
    }, 100);
    $.get('/api/preview_log', {
        server, path,
        project_key: CURRENT_PROJECT_KEY
    }, function(text) {
        clearTimeout(loadingTimer);
        $('#previewContent')[0].textContent = formatLogContent(text) || "Error";
    });
}
// ==========================================
// 内存日志保存方法（直接挂载到全局 window）
// ==========================================
window.saveLogFromMemory = function() {
    if (document.activeElement) document.activeElement.blur();
    const text = $('#previewContent').text();
    if (!text || text.startsWith('Loading')) return;
    const filename = currentPreviewFilename || 'log_export.log';

    const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
        document.body.removeChild(a);
        window.URL.revokeObjectURL(url);
    }, 200);
};

function showMissingSnModal(snList) {
    $('#missingSnContent').val(
        snList.join('\n')
    );
    $('#missingSnCount').text(
        `Total Not Found: ${snList.length}`
    );
    new bootstrap.Modal(
        document.getElementById('missingSnModal')
    ).show();
}