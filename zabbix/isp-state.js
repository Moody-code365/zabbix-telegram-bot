// Предобработка JavaScript для вычисляемого элемента isp.state.
// Формула элемента упаковывает признаки в одно число:
//   (недоступен = 3 минуты нет связи; для удалённой площадки по link.up[адрес]: ни пинга, ни SNMP)
//   1000*(ISP1 недоступен) + 2000*(ISP2 недоступен) + 100*route.active
//   + класс трафика (1 = заметный только на ISP1, 2 = только на ISP2, 3 = низкий на обоих, 4 = заметный на обоих)
//   + 10*(ISP2 > 3×ISP1) + 20*(ISP1 > 3×ISP2)
// Результат: 1/11/21/31 = ISP1, 2/12/22/32 = ISP2, 0/8/9/40 = непонятно (см. карту значений).
var P = parseInt(value, 10), d = Math.floor(P / 1000); P = P % 1000;
var R = Math.floor(P / 100), f = P % 100, ratio = Math.floor(f / 10), t = f % 10;
if (d === 3) return 40;
if (d === 1) return 32;
if (d === 2) return 31;
if (R === 1) { if (t === 2) return 12; if (t === 4 && ratio === 1) return 9; if (t === 3) return 11; return 1; }
if (R === 2) { if (t === 1 || (t === 4 && ratio === 2)) return 9; return 2; }
if (t === 1) return 21; if (t === 2) return 22; if (t === 3) return 0;
if (t === 4) return ratio === 1 ? 22 : (ratio === 2 ? 21 : 9);
return 8;
