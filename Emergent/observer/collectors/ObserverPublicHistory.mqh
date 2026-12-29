#define PUBLIC_FORMAT "observer-public-history-v5"
#define PROBE_VERSION 113

input string WebsiteBindingCode = "";
input string WebsiteUploadUrl = "https://www.cg-fintech.com/api/observer/ingest";
input datetime HistoryFrom = 0;
input datetime HistoryTo = 0;
input bool RememberDevice = true;

string object_prefix = "ObserverPublicHistory_";
string initial_inbox = "ObserverWorkbench\\initial\\";
string initial_receipt = "";
string last_receipt_message = "";
datetime next_sync = 0;
datetime next_version_check = 0;
int synced_history = -1;
int synced_positions = -1;
int opening_history = -1;
bool sync_blocked = false;
string sync_account = "";
string sync_scope = "";
string sync_key = "";
string authorization = "";
string binding_hash = "";
bool using_device = false;
bool binding_required = false;
string device_root = "ObserverPublic\\devices\\";

string Plain(string value)
{
   StringReplace(value, ";", " ");
   StringReplace(value, "\r", " ");
   StringReplace(value, "\n", " ");
   StringReplace(value, "\"", "'");
   return value;
}

string Stamp(datetime value)
{
   return TimeToString(value, TIME_DATE | TIME_SECONDS);
}

string MillisecondStamp(long value)
{
   return Stamp((datetime)(value / 1000)) + "." + StringFormat("%03d", (int)(value % 1000));
}

string CashKind(int type, string comment, double amount)
{
   StringToLower(comment);
   if(amount > 0 && (StringFind(comment, "deposit") >= 0 || StringFind(comment, "入金") >= 0)) return "deposit";
   if(amount < 0 && (StringFind(comment, "withdraw") >= 0 || StringFind(comment, "出金") >= 0)) return "withdrawal";
   return "unknown";
}

bool DemoServerSuffix(string server)
{
   StringTrimLeft(server);
   StringTrimRight(server);
   int end = StringLen(server);
   while(end > 0)
   {
      ushort digit = StringGetCharacter(server, end - 1);
      if(digit < '0' || digit > '9') break;
      end--;
   }
   if(end < StringLen(server))
      while(end > 0)
      {
         ushort separator = StringGetCharacter(server, end - 1);
         if(separator != ' ' && separator != '\t' && separator != '.' && separator != '_' && separator != '-') break;
         end--;
      }
   if(end < 4) return false;
   string suffix = StringSubstr(server, end - 4, 4);
   StringToLower(suffix);
   if(suffix != "demo") return false;
   if(end == 4) return true;
   ushort before = StringGetCharacter(server, end - 5);
   bool lowerOrDigit = (before >= 'a' && before <= 'z') || (before >= '0' && before <= '9');
   bool upper = before >= 'A' && before <= 'Z';
   return (!lowerOrDigit && !upper) || (lowerOrDigit && StringGetCharacter(server, end - 4) == 'D');
}

string ConnectedAccountMode()
{
   if(!TerminalInfoInteger(TERMINAL_CONNECTED) || AccountInfoInteger(ACCOUNT_LOGIN) <= 0)
      return "";
   long mode = AccountInfoInteger(ACCOUNT_TRADE_MODE);
   if(mode == ACCOUNT_TRADE_MODE_DEMO || DemoServerSuffix(AccountInfoString(ACCOUNT_SERVER))) return "demo";
   if(mode == ACCOUNT_TRADE_MODE_REAL) return "real";
   if(mode == ACCOUNT_TRADE_MODE_CONTEST) return "contest";
   return "unknown";
}

void Status(string value)
{
   ObjectSetString(0, object_prefix + "status", OBJPROP_TEXT, value);
   ChartRedraw();
   Print("Observer public: ", value);
}

bool QueueInitial(string file, string filename)
{
   FolderCreate("ObserverWorkbench", FILE_COMMON);
   FolderCreate("ObserverWorkbench\\initial", FILE_COMMON);
   string target = initial_inbox + filename;
   string staging = target + ".part";
   ResetLastError();
   if(!FileCopy(file, 0, staging, FILE_COMMON))
   {
      Print("Observer initial-history queue copy error: ", GetLastError());
      return false;
   }
   ResetLastError();
   if(!FileMove(staging, FILE_COMMON, target, FILE_COMMON))
   {
      Print("Observer initial-history queue publish error: ", GetLastError());
      FileDelete(staging, FILE_COMMON);
      return false;
   }
   initial_receipt = target + ".result";
   last_receipt_message = "";
   if(!EventSetTimer(2))
      Print("Observer receipt timer error: ", GetLastError());
   return true;
}

string VersionText(int version)
{
   return StringFormat("%d.%02d", version / 100, version % 100);
}

void CheckProbeVersion(bool manual)
{
   next_version_check = TimeLocal() + 14400;
   string suffix = "/ingest";
   int length = StringLen(WebsiteUploadUrl);
   if(length <= StringLen(suffix) || StringSubstr(WebsiteUploadUrl, length - StringLen(suffix)) != suffix)
   {
      if(manual) ObjectSetString(0, object_prefix + "release", OBJPROP_TEXT, "请核对 WebsiteUploadUrl 后重试");
      return;
   }
   string platform = ProbePlatform();
   StringToLower(platform);
   string url = StringSubstr(WebsiteUploadUrl, 0, length - StringLen(suffix)) + "/probe/" + platform + "/version";
   char payload[], result[];
   string headers;
   int code = WebRequest("GET", url, "", 2500, payload, result, headers);
   string body = CharArrayToString(result);
   StringTrimLeft(body);
   StringTrimRight(body);
   int release = (int)StringToInteger(body);
   string note = "探针 v" + VersionText(PROBE_VERSION);
   if(code == 200 && release > PROBE_VERSION && IntegerToString(release) == body)
      note += " · 新版 v" + VersionText(release) + "，请到观摩列表下载";
   else if(manual)
      note += code == 200 && release == PROBE_VERSION ? " · 已是最新" : " · 未能核实版本";
   else return;
   ObjectSetString(0, object_prefix + "release", OBJPROP_TEXT, note);
   ChartRedraw();
}

bool OfficialEndpoint()
{
   return WebsiteUploadUrl == "https://www.cg-fintech.com/api/observer/ingest" ||
          WebsiteUploadUrl == "https://cg-fintech.com/api/observer/ingest";
}

// FILE_COMMON survives a chart/EA removal. Only the account-scoped upload
// credential belongs here. Never persist the website password or pairing code.
string Fingerprint(string value)
{
   uchar data[], key[], hash[];
   int n = StringToCharArray(value, data, 0, -1, CP_UTF8);
   if(n <= 1 || ArrayResize(data, n-1) < 0 || CryptEncode(CRYPT_HASH_SHA256, data, key, hash) != 32)
      return "";
   string result = "";
   for(int i = 0; i < 32; ++i) result += StringFormat("%02x", (int)hash[i]);
   return result;
}

string CurrentAccount()
{
   long login = AccountInfoInteger(ACCOUNT_LOGIN);
   string server = AccountInfoString(ACCOUNT_SERVER);
   if(login <= 0 || server == "") return "";
   return WebsiteUploadUrl + "|" + ProbePlatform() + "|" + IntegerToString(login) + "|" + server;
}

bool ValidCredential(string value)
{
   if(StringLen(value) != 32) return false;
   for(int i = 0; i < 32; i++)
   {
      ushort c = StringGetCharacter(value, i);
      if(!(c >= '0' && c <= '9') && !(c >= 'a' && c <= 'z') &&
         !(c >= 'A' && c <= 'Z') && c != '_' && c != '-') return false;
   }
   return true;
}

// An input field stays on the chart when MT switches trading accounts.
// Pin its digest before sending the first request. 0 = another login,
// 1 = pending, 2 = already exchanged. Do not reuse exchanged codes.
int PairingState(string codeHash, bool exchanged = false)
{
   string path = device_root + "pair-" + codeHash;
   int file = FileOpen(path, FILE_COMMON | FILE_READ | FILE_WRITE | FILE_BIN | FILE_ANSI);
   if(file == INVALID_HANDLE) return -1;
   int status = -1;
   if(FileSize(file) == 0)
   {
      if(FileWriteString(file, sync_scope, 64) == 64) status = 1;
   }
   else if(FileSize(file) == 64 || FileSize(file) == 65)
   {
      if(FileReadString(file, 64) != sync_scope) status = 0;
      else status = (FileSize(file) == 64) ? 1 : 2;
   }
   if(exchanged && status == 1)
      status = (FileWriteString(file, "+", 1) == 1) ? 2 : -1;
   FileClose(file);
   return status;
}

bool ReadDevice(string &codeHash, string &token, datetime &through)
{
   string path = device_root + "account-" + sync_scope;
   if(!FileIsExist(path, FILE_COMMON)) return false;
   int file = FileOpen(path, FILE_COMMON | FILE_READ | FILE_SHARE_READ | FILE_TXT | FILE_ANSI);
   if(file == INVALID_HANDLE) return false;
   string scope = FileReadString(file);
   codeHash = FileReadString(file);
   token = FileReadString(file);
   through = (datetime)StringToInteger(FileReadString(file));
   FileClose(file);
   return scope == sync_scope && StringLen(codeHash) == 64 && ValidCredential(token);
}

bool SaveDevice(string token, datetime through)
{
   string path = device_root + "account-" + sync_scope;
   string tmp = path + "." + IntegerToString(ChartID()) + "." + IntegerToString((long)GetTickCount());
   int file = FileOpen(tmp, FILE_COMMON | FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(file == INVALID_HANDLE) return false;
   string data = sync_scope + "\r\n" + binding_hash + "\r\n" + token + "\r\n" + IntegerToString((long)through) + "\r\n";
   bool saved = FileWriteString(file, data) == (uint)StringLen(data);
   FileClose(file);
   if(saved && FileMove(tmp, FILE_COMMON, path, FILE_COMMON | FILE_REWRITE)) return true;
   FileDelete(tmp, FILE_COMMON);
   return false;
}

void RestoreCursor(datetime through)
{
   string ready = sync_key + ".ready";
   if(through > 0 && (!GlobalVariableCheck(ready) || GlobalVariableGet(ready) < (double)through))
      GlobalVariableSet(ready, (double)through);
}

// 1.11 used the beginning of the binding code in its key. Only read that
// legacy key once for the original chart, and keep all new keys opaque.
bool MigrateLegacy()
{
   string old = LegacyKey();
   if(GlobalVariableCheck(old + ".ready"))
      RestoreCursor((datetime)GlobalVariableGet(old + ".ready"));
   string pending = "ObserverPublic\\" + old + ".pending";
   if(!FileIsExist(pending)) return true;
   if(!FileMove(pending, 0, "ObserverPublic\\" + sync_key + ".pending", 0)) return false;
   if(GlobalVariableCheck(old + ".queued"))
      GlobalVariableSet(sync_key + ".queued", GlobalVariableGet(old + ".queued"));
   return true;
}

void BindingNotice(string message)
{
   binding_required = true;
   authorization = "";
   Status(message);
   ObjectSetString(0, object_prefix + "hint", OBJPROP_TEXT, "未上传 · 在参数中填写本账号的新绑定码");
}

void SelectAccount()
{
   string current = CurrentAccount();
   if(current == "" || current == sync_account) return;
   sync_account = current;
   sync_scope = "";
   sync_key = "";
   authorization = "";
   binding_hash = "";
   using_device = false;
   binding_required = false;
   sync_blocked = false;
   synced_history = -1;
   synced_positions = -1;
   opening_history = -1;
   next_sync = 0;
   initial_receipt = "";
   last_receipt_message = "";
   string hint = object_prefix + "hint";
   ObjectSetString(0, hint, OBJPROP_TEXT, "本机模式 · 首次上传官网请按 F7 填绑定码");
   if(!OfficialEndpoint())
   {
      if(WebsiteBindingCode != "") BindingNotice("请核对官网上传地址");
      return;
   }
   sync_scope = Fingerprint(current);
   if(sync_scope == "")
   {
      BindingNotice("账号标识读取失败");
      return;
   }
   string saved_hash, saved_token;
   datetime through = 0;
   bool saved = RememberDevice && ReadDevice(saved_hash, saved_token, through);
   int state = 0;
   if(WebsiteBindingCode != "")
   {
      if(!ValidCredential(WebsiteBindingCode))
      {
         BindingNotice("请在网站生成有效绑定码");
         return;
      }
      binding_hash = Fingerprint(WebsiteBindingCode);
      if(binding_hash != "") state = PairingState(binding_hash);
      if(binding_hash == "" || state < 0)
      {
         BindingNotice("无法保存账号关联，请重新挂载");
         return;
      }
   }
   if(saved && (state != 1 || saved_hash == binding_hash))
   {
      binding_hash = saved_hash;
      authorization = saved_token;
      using_device = true;
   }
   else if(state == 1) authorization = WebsiteBindingCode;
   else if(WebsiteBindingCode != "")
   {
      BindingNotice("当前账号未绑定，请按 F7 换码");
      return;
   }
   else return;
   string key_hash = Fingerprint(sync_scope + "|" + binding_hash);
   if(key_hash == "")
   {
      BindingNotice("无法读取同步标识");
      return;
   }
   sync_key = "Observer113." + StringSubstr(key_hash, 0, 40);
   if(using_device) RestoreCursor(through);
   else if(!MigrateLegacy())
   {
      BindingNotice("旧上传包迁移失败，已保留文件");
      return;
   }
   ObjectSetString(0, hint, OBJPROP_TEXT, using_device ? "网站模式 · 本机已授权，自动续传" :
                   "网站模式 · 等待首次同步");
}

string ResponseDevice(string body)
{
   string field = "\"device_token\"";
   int pos = StringFind(body, field);
   if(pos < 0) return "";
   string tail = StringSubstr(body, pos + StringLen(field));
   StringTrimLeft(tail);
   if(StringSubstr(tail, 0, 1) != ":") return "";
   tail = StringSubstr(tail, 1);
   StringTrimLeft(tail);
   if(StringSubstr(tail, 0, 1) != "\"" || StringSubstr(tail, 33, 1) != "\"") return "";
   string token = StringSubstr(tail, 1, 32);
   return ValidCredential(token) ? token : "";
}

void OnTimer()
{
   if(ConnectedAccountMode() != "") SelectAccount();
   if(authorization != "")
   {
      CheckWebsite();
      if(TimeLocal() >= next_version_check) CheckProbeVersion(false);
      return;
   }
   if(initial_receipt == "" || !FileIsExist(initial_receipt, FILE_COMMON))
      return;
   int receipt = FileOpen(initial_receipt, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ, 0, CP_UTF8);
   if(receipt == INVALID_HANDLE)
      return;
   string state = FileReadString(receipt);
   string message = FileReadString(receipt);
   FileClose(receipt);
   if(message != "" && message != last_receipt_message)
   {
      last_receipt_message = message;
      Status(message);
   }
   if(state == "OK" || state == "ERROR")
   {
      initial_receipt = "";
   }
}

string LegacyKey()
{
   string server = AccountInfoString(ACCOUNT_SERVER);
   uint server_key = 2166136261;
   for(int i = 0; i < StringLen(server); i++)
      server_key = (server_key ^ (uint)StringGetCharacter(server, i)) * 16777619;
   return "Observer." + ProbePlatform() + "." + IntegerToString(server_key) + "." +
          IntegerToString(AccountInfoInteger(ACCOUNT_LOGIN)) +
          "." + StringSubstr(WebsiteBindingCode, 0, 12);
}

bool SendToWebsite(string file, string key)
{
   if(!OfficialEndpoint() || !ValidCredential(authorization) || sync_account != CurrentAccount()) return false;
   int handle = FileOpen(file, FILE_READ | FILE_BIN);
   if(handle == INVALID_HANDLE) return false;
   long size = (long)FileSize(handle);
   char data[], reply[];
   string headers;
   if(size <= 0 || size > 80 * 1024 * 1024 || ArrayResize(data, (int)size) != (int)size ||
      FileReadArray(handle, data, 0, (int)size) != (uint)size)
   {
      FileClose(handle);
      sync_blocked = true;
      Status("历史包无法读取或超过上传限制");
      return false;
   }
   FileClose(handle);
   if(sync_account != CurrentAccount() || ConnectedAccountMode() == "") return false;
   string request = "Content-Type: application/octet-stream\r\nAuthorization: Bearer " + authorization + "\r\n";
   if(RememberDevice && !using_device) request += "X-Observer-Remember: 1\r\n";
   ResetLastError();
   int response = WebRequest("POST", WebsiteUploadUrl, request, 60000, data, reply, headers);
   if(response == 200)
   {
      string body = CharArrayToString(reply, 0, -1, CP_UTF8);
      StringReplace(body, " ", "");
      if(StringFind(body, "\"accepted\":true") < 0)
      {
         Status("网站未确认接收，等待重试");
         return false;
      }
      if(GlobalVariableCheck(key + ".queued"))
         RestoreCursor((datetime)GlobalVariableGet(key + ".queued"));
      GlobalVariableDel(key + ".queued");
      FileDelete(file);
      if(RememberDevice)
      {
         bool just_paired = !using_device;
         if(just_paired)
         {
            string issued = ResponseDevice(body);
            if(issued == "")
            {
               Status("已同步，网站未返回设备授权");
               return true;
            }
            authorization = issued;
            using_device = true;
            PairingState(binding_hash, true);
         }
         datetime cursor = GlobalVariableCheck(key + ".ready") ? (datetime)GlobalVariableGet(key + ".ready") : 0;
         if(!just_paired)
         {
            // Another chart might have replaced this account's credential.
            string stored_hash, stored_token;
            datetime stored_time = 0;
            if(ReadDevice(stored_hash, stored_token, stored_time))
            {
               if(stored_hash != binding_hash || stored_token != authorization)
               {
                  sync_account = "";
                  Status("检测到新授权，正在重新连接");
                  return true;
               }
               if(stored_time > cursor) cursor = stored_time;
            }
         }
         if(!SaveDevice(authorization, cursor))
         {
            Status("已同步，本机设备授权保存失败");
            return true;
         }
         ObjectSetString(0, object_prefix + "hint", OBJPROP_TEXT, "网站模式 · 本机已授权，自动续传");
      }
      Status("已同步到网站，统计由服务器自动生成");
      return true;
   }
   sync_blocked = response >= 400 && response < 500 && response != 408 && response != 429;
   if(response < 0)
      Status("等待联网或在 MT 中允许网站 WebRequest");
   else if(response == 401 || response == 403)
      BindingNotice("授权已失效，请按 F7 填新绑定码");
   else if(sync_blocked)
      Status("同步被拒绝，请核对绑定码和账号（HTTP " + IntegerToString(response) + "）");
   else
      Status("网站暂未确认，稍后自动重试");
   Print("Observer website response: ", response, " / ", GetLastError());
   return false;
}

void CheckWebsite()
{
   if(sync_blocked || TimeLocal() < next_sync || ConnectedAccountMode() == "") return;
   next_sync = TimeLocal() + 30;
   if(!ValidCredential(authorization) || sync_account != CurrentAccount())
   {
      sync_blocked = true;
      Status("请在网站生成有效绑定码");
      return;
   }
   string key = sync_key;
   string file = "ObserverPublic\\" + key + ".pending";
   if(FileIsExist(file))
   {
      SendToWebsite(file, key);
      return;
   }
   bool initial = !GlobalVariableCheck(key + ".ready");
   datetime through = initial ? 0 : (datetime)GlobalVariableGet(key + ".ready");
   if(!initial && HistoryTo > 0 && through >= HistoryTo) return;
   int count = HistoryCount(), positions = OpenPositionCount();
   if(count < 0) return;
   // MT4 may show an empty or partially populated history while switching
   // accounts. Never advance the successful cursor with that empty window.
   if(ProbePlatform() == "MT4" && (count == 0 || (synced_history < 0 && count != opening_history)))
   {
      if(count == 0 && opening_history != 0) Status("等待加载 MT4 账户历史，请选择全部历史");
      opening_history = count;
      next_sync = TimeLocal() + 3;
      return;
   }
   if(!initial && synced_history == count && synced_positions == positions)
   {
      if(TimeCurrent() - through < 900) return;
      // Periodic overlap also detects broker-side corrections that leave the count unchanged.
   }
   if(ExportHistory(initial ? "initial" : "update", initial || through <= 0 ? 0 : (datetime)MathMax(0, through - 86400)))
   {
      synced_history = count;
      synced_positions = positions;
   }
}

bool ReadSpread(MqlTick &tick, double &point)
{
   point = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   return TerminalInfoInteger(TERMINAL_CONNECTED) && SymbolInfoTick(_Symbol, tick) &&
          tick.time > 0 && tick.bid > 0 && tick.ask >= tick.bid && point > 0;
}

void QuerySpread()
{
   MqlTick tick;
   double point;
   if(!ReadSpread(tick, point))
   {
      ObjectSetString(0, object_prefix + "quote_time", OBJPROP_TEXT, "");
      Status("当前品种暂无有效报价，请检查连接");
      return;
   }
   string points = DoubleToString((tick.ask - tick.bid) / point, 2);
   ObjectSetString(0, object_prefix + "quote_time", OBJPROP_TEXT, "服务器报价时间 " + Stamp(tick.time));
   Status(_Symbol + " 点差 " + points + " 点");
}

void Button(string key, string text, int y, color background)
{
   string name = object_prefix + key;
   ObjectCreate(0, name, OBJ_BUTTON, 0, 0, 0);
   ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, 24);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, name, OBJPROP_XSIZE, 340);
   ObjectSetInteger(0, name, OBJPROP_YSIZE, 36);
   ObjectSetInteger(0, name, OBJPROP_BGCOLOR, background);
   ObjectSetInteger(0, name, OBJPROP_COLOR, clrWhite);
   ObjectSetInteger(0, name, OBJPROP_BORDER_COLOR, C'100,130,141');
   ObjectSetInteger(0, name, OBJPROP_FONTSIZE, 11);
   ObjectSetString(0, name, OBJPROP_FONT, "Microsoft YaHei");
   ObjectSetString(0, name, OBJPROP_TEXT, text);
}

void Label(string key, string text, int y, int size)
{
   string name = object_prefix + key;
   ObjectCreate(0, name, OBJ_LABEL, 0, 0, 0);
   ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, 25);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, name, OBJPROP_COLOR, C'233,246,248');
   ObjectSetInteger(0, name, OBJPROP_FONTSIZE, size);
   ObjectSetString(0, name, OBJPROP_FONT, "Microsoft YaHei");
   ObjectSetString(0, name, OBJPROP_TEXT, text);
}

int OnInit()
{
   string panel = object_prefix + "panel";
   ObjectCreate(0, panel, OBJ_RECTANGLE_LABEL, 0, 0, 0);
   ObjectSetInteger(0, panel, OBJPROP_CORNER, CORNER_LEFT_UPPER);
   ObjectSetInteger(0, panel, OBJPROP_XDISTANCE, 14);
   ObjectSetInteger(0, panel, OBJPROP_YDISTANCE, 22);
   ObjectSetInteger(0, panel, OBJPROP_XSIZE, 360);
   ObjectSetInteger(0, panel, OBJPROP_YSIZE, 356);
   ObjectSetInteger(0, panel, OBJPROP_BGCOLOR, C'17,42,51');
   ObjectSetInteger(0, panel, OBJPROP_COLOR, C'81,122,129');
   ObjectSetInteger(0, panel, OBJPROP_SELECTABLE, false);
   Label("heading", "观摩账号评估 · 交易历史与余额", 32, 12);
   Label("hint", "首次调取自动导入本机工作台，CSV 保存在 ObserverPublic", 57, 8);
   Button("initial", "初次调取该账号历史交易数据", 82, C'13,108,101');
   Button("update", "更新历史交易数据", 128, C'45,80,98');
   Button("spread", "查询当前品种点差", 174, C'45,80,98');
   Button("positions", "仅导出当前持仓与余额", 220, C'45,80,98');
   Button("version", "检查探针更新", 266, C'45,80,98');
   string accountMode = ConnectedAccountMode();
   string status = accountMode == "real" ? "实盘账号已就绪" : accountMode == "demo" ? "模拟账号已就绪" :
                   accountMode == "" ? "请先连接交易账号" : "交易账号已就绪";
   Label("status", status, 312, 10);
   Label("quote_time", "", 334, 8);
   Label("release", "探针 v" + VersionText(PROBE_VERSION), 354, 8);
   sync_account = "";
   if(accountMode != "") SelectAccount();
   if(!EventSetTimer(2)) Status("定时同步启动失败，请重新挂载");
   ChartRedraw();
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   EventKillTimer();
   ObjectDelete(0, object_prefix + "initial");
   ObjectDelete(0, object_prefix + "update");
   ObjectDelete(0, object_prefix + "spread");
   ObjectDelete(0, object_prefix + "positions");
   ObjectDelete(0, object_prefix + "version");
   ObjectDelete(0, object_prefix + "release");
   ObjectDelete(0, object_prefix + "heading");
   ObjectDelete(0, object_prefix + "hint");
   ObjectDelete(0, object_prefix + "status");
   ObjectDelete(0, object_prefix + "quote_time");
   ObjectDelete(0, object_prefix + "panel");
}

bool ExportHistory(string mode, datetime after = 0)
{
   string accountMode = ConnectedAccountMode();
   if(accountMode == "")
   {
      Status("请登录并连接实盘或模拟账号");
      return false;
   }
   SelectAccount();
   if(binding_required || CurrentAccount() != sync_account || sync_account == "")
   {
      Status("请核对当前账号和官网绑定码");
      return false;
   }
   long logon = AccountInfoInteger(ACCOUNT_LOGIN);
   string server = AccountInfoString(ACCOUNT_SERVER);
   datetime now = TimeGMT();
   string stamp = Stamp(now);
   string suffix = stamp;
   StringReplace(suffix, ".", "");
   StringReplace(suffix, ":", "");
   StringReplace(suffix, " ", "_");
   string filename = ProbePlatform() + "_" + IntegerToString(logon) + "_" +
                     mode + "_" + suffix + "_" + IntegerToString((long)GetTickCount()) + ".csv";
   bool cloud = authorization != "";
   string key = sync_key;
   if(cloud && mode != "positions" && ProbePlatform() == "MT4" && HistoryCount() == 0)
   {
      Status("请在 MT4 加载账户历史后重试");
      return false;
   }
   string file = "ObserverPublic\\" + (cloud ? key + ".pending" : filename);
   if(cloud && FileIsExist(file))
   {
      sync_blocked = false;
      next_sync = 0;
      return false;
   }
   if(cloud && mode != "initial" && !GlobalVariableCheck(key + ".ready"))
   {
      mode = "initial";
      after = 0;
   }
   if(cloud && mode == "update" && after == 0)
      after = (datetime)MathMax(0, GlobalVariableGet(key + ".ready") - 86400);
   datetime server_time = TimeCurrent();
   datetime before = HistoryTo > 0 && HistoryTo < server_time ? HistoryTo : server_time;
   if(HistoryFrom > after) after = HistoryFrom;
   if(mode != "positions" && (before <= 0 || after > before))
   {
      Status("历史时间范围无效，请检查探针参数（按券商服务器时间填写）");
      return false;
   }
   string temporary = file + ".tmp";
   int handle = FileOpen(temporary, FILE_WRITE | FILE_CSV | FILE_ANSI, ';', CP_UTF8);
   if(handle == INVALID_HANDLE)
   {
      Status("创建文件失败，请查看终端日志");
      return false;
   }
   ObjectSetString(0, object_prefix + "quote_time", OBJPROP_TEXT, "");
   Status(mode == "positions" ? "正在读取当前持仓..." : "正在读取终端可见的交易历史...");
   double margin = AccountInfoDouble(ACCOUNT_MARGIN);
   MqlTick tick;
   double point;
   bool quoted = ReadSpread(tick, point);
   uint written = FileWrite(handle, PUBLIC_FORMAT, ProbePlatform(), Plain(server), IntegerToString(logon),
                            AccountInfoString(ACCOUNT_CURRENCY), accountMode, mode, stamp, Stamp(TimeCurrent()),
                            AccountInfoDouble(ACCOUNT_BALANCE), AccountInfoDouble(ACCOUNT_EQUITY),
                            AccountInfoDouble(ACCOUNT_CREDIT), AccountInfoDouble(ACCOUNT_PROFIT), margin,
                            margin > 0 ? DoubleToString(AccountInfoDouble(ACCOUNT_MARGIN_LEVEL), 8) : "",
                            quoted ? Plain(_Symbol) : "", quoted ? Stamp(tick.time) : "",
                            quoted ? DoubleToString(tick.bid, _Digits) : "",
                            quoted ? DoubleToString(tick.ask, _Digits) : "",
                            quoted ? DoubleToString(point, _Digits) : "");
   uint columns = FileWrite(handle, "kind", "ticket", "position", "symbol", "side", "opened", "closed", "lots",
                        "entry", "exit", "profit", "commission", "swap", "fee", "magic", "origin",
                        "cash_kind", "amount", "deal_type", "deal_entry", "reason", "comment");
   int positions = written > 0 && columns > 0 ? WritePositions(handle) : -1;
   int count = positions < 0 ? -1 : mode == "positions" ? 0 : WriteHistory(handle, after, before);
   FileClose(handle);
   if(count >= 0 && sync_account == CurrentAccount() && ConnectedAccountMode() == accountMode && logon == AccountInfoInteger(ACCOUNT_LOGIN) &&
      server == AccountInfoString(ACCOUNT_SERVER) && FileMove(temporary, 0, file, 0))
   {
      if(cloud)
      {
         if(mode != "positions") GlobalVariableSet(key + ".queued", (double)before);
         sync_blocked = false;
         next_sync = 0;
      }
      else if(mode == "initial")
      {
         if(QueueInitial(file, filename))
            Status("已提交 " + IntegerToString(count) + " 条历史，等待本机工作台导入");
         else
            Status("提交失败，原始 CSV 已保留，请查看终端日志");
      }
      else
         Status(IntegerToString(count) + " 条历史、" + IntegerToString(positions) + " 笔持仓已导出");
      Print("Observer public file: ", file);
      return true;
   }
   else
   {
      FileDelete(temporary);
      Status("导出未完成，请查看日志后重试");
      return false;
   }
}

void OnChartEvent(const int id, const long &lparam, const double &dparam, const string &sparam)
{
   if(id != CHARTEVENT_OBJECT_CLICK) return;
   if(sparam == object_prefix + "version")
   {
      ObjectSetInteger(0, sparam, OBJPROP_STATE, false);
      CheckProbeVersion(true);
      return;
   }
   if(sparam == object_prefix + "spread")
   {
      ObjectSetInteger(0, sparam, OBJPROP_STATE, false);
      QuerySpread();
      return;
   }
   if(sparam != object_prefix + "initial" && sparam != object_prefix + "update" && sparam != object_prefix + "positions") return;
   ObjectSetInteger(0, sparam, OBJPROP_STATE, false);
   ExportHistory(StringSubstr(sparam, StringLen(object_prefix)));
}
