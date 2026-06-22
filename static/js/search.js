/**
 * 科学计数法转换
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

// 全局变量
let cursorMap = {};
let currentPage = 1;
let table = null;

$(document).ready(function() {

    const urlParams = new URLSearchParams(window.location.search);
    const sn = urlParams.get('s_sn');
    const pn = urlParams.get('s_pn');

    if (sn) $('#s_sn').val(sn);
    if (pn) $('#s_pn').val(pn);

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

        initDataTable();
    });

});


// 重置 cursor（重要）
function resetCursor() {
    cursorMap = {};
    currentPage = 1;
}


// 初始化表格
function initDataTable() {

    table = $('#logTable').DataTable({
        processing: true,
        serverSide: true,
        searching: false,

        ajax: function(data, callback) {

            let page = Math.floor(data.start / data.length) + 1;
            currentPage = page;

            let last_time = (page > 1) ? cursorMap[page - 1] : null;

            // 清洗SN
            let cleanSn = $('#s_sn').val()
                ? $('#s_sn').val().replace(/[\s,，;；\n\r\t]+/g, ',').replace(/^,|,$/g, '')
                : '';

            $.post('/api/logs_hybrid', {
                project_key: CURRENT_PROJECT_KEY,
                start: data.start,
                length: data.length,
                last_time: last_time,

                s_year: $('#s_year').val(),
                s_machine: $('#s_machine').val(),
                s_pn: $('#s_pn').val(),
                s_status: $('#s_status').val(),
                s_stage: $('#s_stage').val(),
                s_sn: cleanSn

            }, function(res) {
                if (res.mode === "batch" && res.data.length === 0) {
                        alert("❌ No records found for all SNs.");
                }
                // 批量 SN 提示
                if (res.mode === "batch" && res.missing_sns && res.missing_sns.length > 0) {
                    let preview = res.missing_sns.slice(0, 10).join('\n');
                    let msg = "⚠ Some SN(s) not found:\n\n" + preview;
                    if (res.missing_sns.length > 10) {
                        msg += `\n\n... (${res.missing_sns.length - 10} more)`;
                    }
                    alert(msg);
                }
                if (res.mode === "cursor") {
                    if (res.data.length > 0) {
                        cursorMap[page] = res.data[res.data.length - 1].log_time;
                    }
                    callback({
                        draw: data.draw,
                        data: res.data,
                        recordsTotal: page * data.length + (res.has_more ? data.length * 5 : 0),
                        recordsFiltered: page * data.length + (res.has_more ? data.length * 5 : 0)
                    });

                } else {

                    callback({
                        draw: data.draw,
                        data: res.data,
                        recordsTotal: res.recordsTotal,
                        recordsFiltered: res.recordsFiltered
                    });
                }
            });
        },

        columns: [
            {
                data: null,
                orderable: false,
                render: row => `
                    <input type="checkbox" class="row-checkbox"
                    data-server="${row.server}" data-path="${row.path}">
                `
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
                orderable: false,
                render: row => `
                    <div class="btn-group btn-group-sm">
                        <button type="button"class="btn btn-outline-primary py-0"
                            onclick="openPreview('${row.server}', '${row.path}')">View
                        </button>
                        <a href="/api/download/${row.server}/${row.path}?project_key=${CURRENT_PROJECT_KEY}"
                           class="btn btn-outline-success py-0">
                            <i class="bi bi-download"></i>
                        </a>
                    </div>
                `
            }
        ],

        pageLength: 25,
        order: [[1, 'desc']]
    });

    // 防止跳页
    $('#logTable').on('page.dt', function() {
        let newPage = table.page.info().page + 1;

        if (Math.abs(newPage - currentPage) > 1) {
            resetCursor();
            table.page(0).draw(false);
        }
    });

    // 搜索
    $('#btn_search').on('click', function() {
        resetCursor();
        table.page(0).draw(false);
    });

    $('#btn_reset').on('click', function() {
        $('#searchForm')[0].reset();
        resetCursor();
        table.page(0).draw(false);
    });

    $('#searchForm').find('select').off('change').on('change', function() {
        $('#btn_search').click();
    });
    
    // Enter触发
    $('#searchForm').find('input, textarea').off('keydown').on('keydown', function(e) {
        if (e.which === 13 && !e.shiftKey) {
            e.preventDefault();
            $('#btn_search').click();
        }
    });

}

// preview
function openPreview(server, path) {
    $('#previewModal').modal('show');
    let loadingTimer = setTimeout(() => {
            $('#previewContent').text("Loading...");
    }, 100);
    $.get('/api/preview_log', {
        server, path,
        project_key: CURRENT_PROJECT_KEY
    }, function(text) {
        clearTimeout(loadingTimer);
        $('#previewContent')[0].textContent = text || "Error";
    });
}
