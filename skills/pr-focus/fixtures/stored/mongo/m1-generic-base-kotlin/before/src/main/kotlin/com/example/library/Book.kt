package com.example.library

import org.springframework.data.annotation.Id
import org.springframework.data.mongodb.core.mapping.Document

@Document("books")
class Book(
    @Id val id: String,
    detail: Fee,
) : Priced<Fee>(detail)
