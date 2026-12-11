package com.example.library

import org.springframework.data.annotation.Id
import org.springframework.data.mongodb.core.mapping.Document

fun Book.parsedGenre(): Genre = Genre.valueOf(genre)
