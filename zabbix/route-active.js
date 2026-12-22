// Предобработка JavaScript для элемента route.active (зависимый от routes.walk).
// Возвращает 1 = ISP1, 2 = ISP2, 0 = не удалось определить.
var if1 = parseInt('{$ISP1.IFINDEX}', 10), if2 = parseInt('{$ISP2.IFINDEX}', 10);
function n(ip) { var p = ip.split('.'); return ((+p[0] << 24) >>> 0) + (+p[1] << 16) + (+p[2] << 8) + (+p[3]); }
var metric = {}, status = {}, addrIf = {}, addrMask = {};
value.split('\n').forEach(function (l) {
    var m = l.match(/\.4\.24\.4\.1\.(11|16)\.0\.0\.0\.0\.0\.0\.0\.0\.0\.(\d+\.\d+\.\d+\.\d+) = INTEGER: (\d+)/);
    if (m) { if (m[1] === '11') metric[m[2]] = +m[3]; else status[m[2]] = +m[3]; return; }
    m = l.match(/\.4\.20\.1\.2\.(\d+\.\d+\.\d+\.\d+) = INTEGER: (\d+)/);
    if (m) { addrIf[m[1]] = +m[2]; return; }
    m = l.match(/\.4\.20\.1\.3\.(\d+\.\d+\.\d+\.\d+) = IpAddress: (\d+\.\d+\.\d+\.\d+)/);
    if (m) addrMask[m[1]] = m[2];
});
var best = null, tie = false;
Object.keys(metric).forEach(function (gw) {
    if (status[gw] !== undefined && status[gw] !== 1) return;
    if (best === null || metric[gw] < metric[best]) { best = gw; tie = false; }
    else if (metric[gw] === metric[best]) tie = true;
});
if (best === null || tie) return 0;
var g = n(best), ifx = null;
Object.keys(addrIf).forEach(function (a) {
    var mk = addrMask[a];
    if (!mk || mk === '255.255.255.255') return;
    var mm = n(mk);
    if (((n(a) & mm) >>> 0) === ((g & mm) >>> 0)) ifx = addrIf[a];
});
if (ifx === if1) return 1;
if (ifx === if2) return 2;
return 0;
