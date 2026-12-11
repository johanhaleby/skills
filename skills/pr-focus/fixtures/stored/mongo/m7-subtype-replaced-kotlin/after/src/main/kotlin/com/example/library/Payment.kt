package com.example.library

import org.springframework.data.annotation.Id
import org.springframework.data.mongodb.core.mapping.Document

sealed interface Payment

data class CreditCard(val number: String, val brand: String? = null) : Payment
