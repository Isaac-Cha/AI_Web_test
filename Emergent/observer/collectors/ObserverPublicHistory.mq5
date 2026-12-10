#property version "1.11"
#property strict
#include "ObserverPublicHistory.mqh"

string ProbePlatform()
{
   return "MT5";
}

int HistoryCount()
{
   return HistorySelect(TimeCurrent() - 86400, TimeCurrent()) ? HistoryDealsTotal() : -1;
}

int OpenPositionCount() { return PositionsTotal(); }

int WriteHistory(int handle, datetime after, datetime before)
{
   if(!HistorySelect(after, before)) return -1;
   int total = HistoryDealsTotal();
   int written = 0;
   for(int i = 0; i < total; i++)
   {
      ulong ticket = HistoryDealGetTicket(i);
      if(IsStopped() || ticket == 0) return -1;
      long type = HistoryDealGetInteger(ticket, DEAL_TYPE);
      double profit = HistoryDealGetDouble(ticket, DEAL_PROFIT);
      string cash = "";
      if(type == DEAL_TYPE_BALANCE)
         cash = "terminal_balance";
      if(FileWrite(handle, "deal", (string)ticket, IntegerToString(HistoryDealGetInteger(ticket, DEAL_POSITION_ID)),
                   Plain(HistoryDealGetString(ticket, DEAL_SYMBOL)), "", "",
                   MillisecondStamp(HistoryDealGetInteger(ticket, DEAL_TIME_MSC)), HistoryDealGetDouble(ticket, DEAL_VOLUME),
                   HistoryDealGetDouble(ticket, DEAL_PRICE), "", profit, HistoryDealGetDouble(ticket, DEAL_COMMISSION),
                   HistoryDealGetDouble(ticket, DEAL_SWAP), HistoryDealGetDouble(ticket, DEAL_FEE),
                   IntegerToString(HistoryDealGetInteger(ticket, DEAL_MAGIC)), "", cash, "", type,
                   HistoryDealGetInteger(ticket, DEAL_ENTRY), HistoryDealGetInteger(ticket, DEAL_REASON),
                   type == DEAL_TYPE_BUY || type == DEAL_TYPE_SELL ? "" : Plain(HistoryDealGetString(ticket, DEAL_COMMENT))) == 0)
         return -1;
      written++;
   }
   return written;
}

int WritePositions(int handle)
{
   int total = PositionsTotal();
   for(int i = 0; i < total; i++)
   {
      ulong ticket = PositionGetTicket(i);
      if(IsStopped() || ticket == 0 || !PositionSelectByTicket(ticket)) return -1;
      if(FileWrite(handle, "position", (string)ticket, IntegerToString(PositionGetInteger(POSITION_IDENTIFIER)),
                   Plain(PositionGetString(POSITION_SYMBOL)),
                   PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY ? "buy" : "sell",
                   MillisecondStamp(PositionGetInteger(POSITION_TIME_MSC)), "", PositionGetDouble(POSITION_VOLUME),
                   PositionGetDouble(POSITION_PRICE_OPEN), "", PositionGetDouble(POSITION_PROFIT), "",
                   PositionGetDouble(POSITION_SWAP), "", IntegerToString(PositionGetInteger(POSITION_MAGIC)),
                   "", "", "", "", "", "", "") == 0)
         return -1;
   }
   return PositionsTotal() == total ? total : -1;
}
