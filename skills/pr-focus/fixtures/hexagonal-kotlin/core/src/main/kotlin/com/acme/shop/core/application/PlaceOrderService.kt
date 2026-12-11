package com.acme.shop.core.application

import com.acme.shop.core.application.port.out.OrderStore
import com.acme.shop.core.domain.Order

class PlaceOrderService(private val orderStore: OrderStore) {
    fun place(order: Order) {
        orderStore.persist(order)
    }
}
