// Медиатип Zabbix (тип Webhook): отправляет параметры алерта боту.
var p = JSON.parse(value);
var url = p.url;
var secret = p.secret;
delete p.url;
delete p.secret;

var req = new HttpRequest();
req.addHeader('Content-Type: application/json');
if (secret) {
    req.addHeader('X-Zabbix-Secret: ' + secret);
}
var resp = req.post(url, JSON.stringify(p));
if (req.getStatus() !== 200) {
    throw 'Бот ответил HTTP ' + req.getStatus() + ': ' + resp;
}
return 'OK';
