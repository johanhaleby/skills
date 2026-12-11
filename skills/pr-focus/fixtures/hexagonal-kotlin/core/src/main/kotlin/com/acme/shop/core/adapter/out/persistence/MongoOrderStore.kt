package com.acme.shop.core.adapter.out.persistence

import com.acme.shop.core.application.port.out.OrderStore
import com.acme.shop.core.domain.Order

class MongoOrderStore : OrderStore {
    override fun find(id: String): Order? = null
    override fun persist(order: Order) {}
}
