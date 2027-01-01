"use client";

import { create } from "zustand";
import { api } from "@/lib/api/client";

/**
 * What the books read from Operations: the purchase orders a bill can be for, the HSN codes of its
 * items, and what the stock is worth (in every location and on the road, batches included). The server gives it to people with
 * Finance, who need no right to change stock for it. Nothing here is saved.
 */
export interface GoodsOrder { id: string; number: string; vendor: string; date: string; lines: { qty: number; received: number; rate: number }[] }

interface ServerGoods {
  orders: { id: string; number: string; vendor: string; booked_on: string; lines: { qty: number; received: number; rate_paise: number }[] }[];
  items: { name: string; hsn: string }[];
  stock_value_paise: number;
}

export const useGoodsStore = create<{ orders: GoodsOrder[]; items: { name: string; hsn: string }[]; stockValue: number }>()(() => ({ orders: [], items: [], stockValue: 0 }));

export async function syncGoods(): Promise<void> {
  const goods = await api<ServerGoods>("/finance/goods");
  useGoodsStore.setState({
    items: goods.items,
    stockValue: goods.stock_value_paise / 100,
    orders: goods.orders.map((order) => ({
      id: order.id,
      number: order.number,
      vendor: order.vendor,
      date: order.booked_on,
      lines: order.lines.map((line) => ({ qty: line.qty, received: line.received, rate: line.rate_paise / 100 })),
    })),
  });
}

export const orderedValue = (order: GoodsOrder) => order.lines.reduce((sum, line) => sum + line.qty * line.rate, 0);
export const receivedValue = (order: GoodsOrder) => order.lines.reduce((sum, line) => sum + line.received * line.rate, 0);
