package com.example.library

import org.springframework.data.mongodb.core.mapping.Document

@Document
data class Order(
    val id: String,
    val lines: Many<Line>,
)
