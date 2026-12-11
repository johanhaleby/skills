package com.acme.shop.core.application.port.out

import com.acme.shop.core.domain.Order

interface OrderStore {
    fun find(id: String): Order?
    fun persist(order: Order)
}
