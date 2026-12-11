package com.example.library

import org.springframework.data.annotation.Id
import org.springframework.data.mongodb.core.mapping.Document

sealed interface Payment

data class Voucher(val number: String) : Payment
