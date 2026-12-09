#property version "1.10"
#property strict
#include "ObserverPublicHistory.mqh"

string ProbePlatform()
{
   return "MT4";
}

int HistoryCount() { return OrdersHistoryTotal(); }
int OpenPositionCount() { return OrdersTotal(); }

int WriteHistory(int handle, datetime after, datetime before)
{
   int total = OrdersHistoryTotal();
   int written = 0;
   for(int i = 0; i < total; i++)
   {
      if(IsStopped() || !OrderSelect(i, SELECT_BY_POS, MODE_HISTORY)) return -1;
      int type = OrderType();
      datetime stamp = type == OP_BUY || type == OP_SELL ? OrderCloseTime() : OrderOpenTime();
      if(stamp < after || stamp > before) continue;
      if(type == OP_BUY || type == OP_SELL)
      {
         if(OrderCloseTime() <= 0) continue;
         if(FileWrite(handle, "trade", OrderTicket(), OrderTicket(), Plain(OrderSymbol()), type == OP_BUY ? "buy" : "sell",
                      Stamp(OrderOpenTime()), Stamp(OrderCloseTime()), OrderLots(), OrderOpenPrice(), OrderClosePrice(),
                      OrderProfit(), OrderCommission(), OrderSwap(), 0, OrderMagicNumber(), "", "", "", "", "", "", "") == 0)
            return -1;
         written++;
      }
      else if(type == 6 || type == 7)
      {
         string kind = type == 7 ? "credit" : "terminal_balance";
         if(FileWrite(handle, "cash", OrderTicket(), "", "", "", "", Stamp(OrderOpenTime()), "", "", "",
                      "", "", "", "", "", "", kind, OrderProfit(), "", "", "", Plain(OrderComment())) == 0)
            return -1;
         written++;
      }
   }
   if(OrdersHistoryTotal() != total) return -1;
   return written;
}

int WritePositions(int handle)
{
   int total = OrdersTotal(), written = 0;
   for(int i = 0; i < total; i++)
   {
      if(IsStopped() || !OrderSelect(i, SELECT_BY_POS, MODE_TRADES)) return -1;
      int type = OrderType();
      if(type != OP_BUY && type != OP_SELL) continue;
      if(FileWrite(handle, "position", OrderTicket(), OrderTicket(), Plain(OrderSymbol()), type == OP_BUY ? "buy" : "sell",
                   Stamp(OrderOpenTime()), "", OrderLots(), OrderOpenPrice(), "", OrderProfit(),
                   OrderCommission(), OrderSwap(), "", OrderMagicNumber(), "", "", "", "", "", "", "") == 0)
         return -1;
      written++;
   }
   return OrdersTotal() == total ? written : -1;
}
